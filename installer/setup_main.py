"""Ferry 安装器：可见的安装流程 + 安全替换 + 安装后校验。

为什么重写（旧版踩过的坑）：
- 旧版是「静默解压」：双击后没有任何界面，用户以为没反应；
- 旧版用 `subprocess.Popen(taskkill)` 却不等它结束，就 `sleep(1.2)` 立刻解压。
  Ferry 还在运行时，`python313.dll` / `Ferry.exe` 被占用 → extractall 抛异常，
  windowed 模式没有控制台 → 异常静默消失，用户得到一个「半个安装」，
  下次启动就报 `Failed to load Python DLL ... 找不到指定的模块`；
- 旧版在旧目录上原地覆盖，新旧版本文件混在一起，问题更难查；
- 旧版错误分支用 tkinter，而打包环境里没有 tkinter —— 出错也弹不出提示。

现在的做法：
- 三步可见流程：欢迎（版本/路径）→ 进度窗口 → 完成（可直接启动）；
- 先等 Ferry 真正退出，再「全新解压到临时目录」，校验关键文件齐全后才替换，
  失败自动回滚到上一版本；
- 全程写 install.log，出错弹原生提示框并给出可执行的建议。
"""
from __future__ import annotations

import base64
import ctypes
import os
import shutil
import subprocess
import sys
import time
import winreg
import zipfile
from pathlib import Path

APP_NAME = "Ferry"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# 这些文件缺一个，程序就起不来 —— 解压后必须逐一确认。
# cryptography 的 _rust.pyd 是原生扩展，最容易被安全软件误删，必须单列出来查。
REQUIRED_FILES = (
    "Ferry.exe",
    "_internal/python313.dll",
    "_internal/cryptography/hazmat/bindings/_rust.pyd",
)
MIN_FILE_COUNT = 800  # 正常包 1200+ 个文件，低于这个数说明解压不完整


# --------------------------------------------------------------------- 基础设施
def resource(name: str) -> Path:
    """定位随包资源。打包后取 _MEIPASS；源码运行时优先脚本目录（便于本地验证）。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass) / name
    here = Path(__file__).resolve().parent
    if (here / name).exists():
        return here / name
    return Path(sys.executable).parent / name


def child_env() -> dict:
    """onefile 父进程的 _MEIPASS 环境变量会污染子进程，必须剥掉。"""
    env = dict(os.environ)
    for key in [k for k in env if k.startswith(("_MEIPASS", "_PYI"))]:
        env.pop(key, None)
    return env


def _read_existing_install_dir() -> Path | None:
    try:
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Ferry"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            raw, _ = winreg.QueryValueEx(key, "InstallLocation")
            text = str(raw or "").strip()
            if text:
                candidate = Path(text)
                if candidate.drive and Path(candidate.drive + "\\").exists():
                    return candidate
    except OSError:
        pass
    return None


def default_install_dir() -> Path:
    """默认安装路径：优先已有安装目录，其次非系统盘（D:/E:/F:/G:），最后回退 %LOCALAPPDATA%。"""
    existing = _read_existing_install_dir()
    if existing:
        return existing
    for drive in ("D:/", "E:/", "F:/", "G:/"):
        root = Path(drive)
        if root.exists():
            return root / APP_NAME
    return Path(os.environ["LOCALAPPDATA"]) / "Programs" / APP_NAME


def normalize_target_dir(raw: str | Path) -> Path:
    """规范化用户选择的目录：避免直接装进盘符根目录或覆盖已有父目录。"""
    text = str(raw or "").strip().strip('"')
    if not text:
        return default_install_dir()
    path = Path(text).expanduser()
    try:
        path = path.resolve(strict=False)
    except OSError:
        pass
    # 选中盘符根目录（如 D:\）或现有非 Ferry 目录时，自动补一层 \Ferry，避免替换整个目录
    if path.parent == path:
        return path / APP_NAME
    if path.name.lower() != APP_NAME.lower() and path.exists() and not (path / "Ferry.exe").exists():
        try:
            if any(path.iterdir()):
                return path / APP_NAME
        except OSError:
            return path / APP_NAME
    return path


def validate_target_dir(path: Path) -> str:
    """校验安装路径是否合法，返回空字符串表示通过。"""
    if not path.is_absolute():
        return "安装路径必须是完整绝对路径（例如 D:\\Ferry）。"
    if path.parent == path:
        return f"不能直接安装到磁盘根目录（{path}），请指定子文件夹（例如 {path / APP_NAME}）。"
    drive_root = Path(path.drive + "\\") if path.drive else None
    if drive_root and not drive_root.exists():
        return f"目标磁盘不存在：{path.drive}"
    return ""


def target_dir() -> Path:
    # 命令行 --dir=xxx 或 FERRY_INSTALL_DIR 优先
    for idx, arg in enumerate(sys.argv[1:]):
        low = arg.lower()
        if low.startswith("--dir="):
            return normalize_target_dir(arg.split("=", 1)[1])
        if low == "--dir" and idx + 2 < len(sys.argv):
            return normalize_target_dir(sys.argv[idx + 2])
    override = os.environ.get("FERRY_INSTALL_DIR")
    if override:
        return Path(override)
    return default_install_dir()


def log_path() -> Path:
    # 放在程序目录外侧：即使安装失败、目录被回滚，日志也还在
    return Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Ferry-install.log"


_LOGFILE = None


def log(message: str) -> None:
    global _LOGFILE
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
    try:
        if _LOGFILE is None:
            p = log_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            _LOGFILE = open(p, "a", encoding="utf-8")
        _LOGFILE.write(line + "\n")
        _LOGFILE.flush()
    except Exception:
        pass


def alert(title: str, text: str, flags: int = 0x10) -> None:
    """原生提示框。flags 默认 MB_ICONERROR。"""
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title, flags | 0x10000 | 0x40000)
    except Exception:
        pass


def ask(title: str, text: str) -> bool:
    """是/否 对话框，返回是否选择「是」。"""
    try:
        # MB_YESNO | MB_ICONQUESTION，返回值 6 = Yes
        return ctypes.windll.user32.MessageBoxW(0, text, title, 0x4 | 0x20 | 0x10000) == 6
    except Exception:
        return True


def _welcome_dialog_script() -> str:
    return r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$version = $env:FERRY_VERSION
$initial = $env:FERRY_DEFAULT_DIR
$outFile = $env:FERRY_PICK_OUT

$f = New-Object System.Windows.Forms.Form
$f.Text = "安装 Ferry $version"
$f.ClientSize = New-Object System.Drawing.Size(520, 232)
$f.StartPosition = 'CenterScreen'
$f.FormBorderStyle = 'FixedDialog'
$f.MaximizeBox = $false
$f.MinimizeBox = $false
$f.BackColor = [System.Drawing.Color]::FromArgb(247, 248, 252)
$f.TopMost = $true

$title = New-Object System.Windows.Forms.Label
$title.Text = "安装 Ferry $version"
$title.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 13, [System.Drawing.FontStyle]::Bold)
$title.ForeColor = [System.Drawing.Color]::FromArgb(22, 24, 38)
$title.SetBounds(24, 18, 470, 28)

$sub = New-Object System.Windows.Forms.Label
$sub.Text = '可自由选择任意磁盘目录（安装前自动关闭运行中的 Ferry，保留原有记录与设置）'
$sub.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9)
$sub.ForeColor = [System.Drawing.Color]::FromArgb(95, 102, 122)
$sub.SetBounds(24, 48, 472, 22)

$lbl = New-Object System.Windows.Forms.Label
$lbl.Text = '安装位置：'
$lbl.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9.5)
$lbl.ForeColor = [System.Drawing.Color]::FromArgb(30, 34, 48)
$lbl.SetBounds(24, 84, 90, 22)

$tb = New-Object System.Windows.Forms.TextBox
$tb.Text = $initial
$tb.Font = New-Object System.Drawing.Font('Consolas', 10)
$tb.SetBounds(24, 108, 382, 26)

$browse = New-Object System.Windows.Forms.Button
$browse.Text = '浏览...'
$browse.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9)
$browse.SetBounds(414, 107, 82, 28)

$space = New-Object System.Windows.Forms.Label
$space.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 8.5)
$space.ForeColor = [System.Drawing.Color]::FromArgb(91, 92, 230)
$space.SetBounds(24, 140, 472, 20)

$updateSpace = {
  try {
    $raw = $tb.Text.Trim()
    if ($raw.Length -ge 2 -and $raw[1] -eq ':') {
      $drv = New-Object System.IO.DriveInfo($raw.Substring(0, 1))
      if ($drv.IsReady) {
        $gb = [math]::Round($drv.AvailableFreeSpace / 1GB, 1)
        $space.Text = "$($drv.Name) 可用空间：$gb GB（约需 350 MB）"
        return
      }
    }
    $space.Text = '请输入有效的本地磁盘路径，例如 D:\Ferry'
  } catch {
    $space.Text = ''
  }
}
$tb.Add_TextChanged($updateSpace)
& $updateSpace

$browse.Add_Click({
  $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
  $dlg.Description = '选择 Ferry 安装目录（若选其他文件夹，将在其下创建 Ferry 子目录）'
  $dlg.ShowNewFolderButton = $true
  if ($tb.Text -and (Test-Path $tb.Text)) {
    $dlg.SelectedPath = $tb.Text
  } elseif ($tb.Text) {
    $p = Split-Path -Parent $tb.Text
    if ($p -and (Test-Path $p)) { $dlg.SelectedPath = $p }
  }
  if ($dlg.ShowDialog($f) -eq [System.Windows.Forms.DialogResult]::OK) {
    $picked = $dlg.SelectedPath.TrimEnd('\')
    if (-not $picked.ToLower().EndsWith('\ferry') -and $picked.ToLower() -ne 'ferry') {
      $picked = $picked + '\Ferry'
    }
    $tb.Text = $picked
  }
})

$okBtn = New-Object System.Windows.Forms.Button
$okBtn.Text = '开始安装'
$okBtn.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9.5, [System.Drawing.FontStyle]::Bold)
$okBtn.BackColor = [System.Drawing.Color]::FromArgb(91, 92, 230)
$okBtn.ForeColor = [System.Drawing.Color]::White
$okBtn.FlatStyle = 'Flat'
$okBtn.FlatAppearance.BorderSize = 0
$okBtn.SetBounds(300, 178, 102, 34)
$okBtn.DialogResult = [System.Windows.Forms.DialogResult]::OK

$cancelBtn = New-Object System.Windows.Forms.Button
$cancelBtn.Text = '取消'
$cancelBtn.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9.5)
$cancelBtn.SetBounds(412, 178, 84, 34)
$cancelBtn.DialogResult = [System.Windows.Forms.DialogResult]::Cancel

$f.AcceptButton = $okBtn
$f.CancelButton = $cancelBtn
$f.Controls.AddRange(@($title, $sub, $lbl, $tb, $browse, $space, $okBtn, $cancelBtn))

if ($f.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
  [System.IO.File]::WriteAllText($outFile, $tb.Text.Trim(), [System.Text.Encoding]::UTF8)
}
"""


def choose_install_dir(version: str, default_dir: Path) -> Path | None:
    """显示可选择任意盘符/目录的安装欢迎窗；取消返回 None。"""
    import tempfile

    out_file = Path(tempfile.gettempdir()) / f"ferry-install-dir-{os.getpid()}.txt"
    try:
        out_file.unlink(missing_ok=True)
    except OSError:
        pass
    env = child_env()
    env["FERRY_VERSION"] = version
    env["FERRY_DEFAULT_DIR"] = str(default_dir)
    env["FERRY_PICK_OUT"] = str(out_file)
    encoded = base64.b64encode(_welcome_dialog_script().encode("utf-16le")).decode("ascii")
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
            env=env,
            creationflags=NO_WINDOW,
            check=False,
        )
        if out_file.exists():
            picked = out_file.read_text("utf-8-sig").strip()
            out_file.unlink(missing_ok=True)
            if picked:
                return normalize_target_dir(picked)
        return None
    except Exception as exc:
        log(f"welcome dialog failed: {exc!r}")
        ok = ask(
            f"安装 Ferry {version}",
            f"即将把 Ferry {version} 安装到：\n{default_dir}\n\n"
            "安装前会自动关闭正在运行的 Ferry，原有下载记录与设置会保留。\n\n"
            "现在开始安装吗？",
        )
        return default_dir if ok else None


# --------------------------------------------------------------------- 进度窗口
def _progress_window_script() -> str:
    return r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()
$f = New-Object System.Windows.Forms.Form
$f.Text = 'Ferry 安装程序'
$f.ClientSize = New-Object System.Drawing.Size(440, 158)
$f.StartPosition = 'CenterScreen'
$f.FormBorderStyle = 'FixedDialog'
$f.MaximizeBox = $false
$f.MinimizeBox = $false
$f.ControlBox = $false
$f.BackColor = [System.Drawing.Color]::FromArgb(239,236,228)
$f.TopMost = $true
$t = New-Object System.Windows.Forms.Label
$t.Text = '正在安装 Ferry'
$t.Font = New-Object System.Drawing.Font('Segoe UI', 12)
$t.SetBounds(24, 22, 390, 26)
$bar = New-Object System.Windows.Forms.ProgressBar
$bar.SetBounds(24, 60, 392, 16)
$bar.Minimum = 0
$bar.Maximum = 100
$s = New-Object System.Windows.Forms.Label
$s.Text = '准备中…'
$s.SetBounds(24, 84, 392, 18)
$s.AutoEllipsis = $true
$f.Controls.AddRange(@($t, $bar, $s))
$path = $env:FERRY_PROGRESS
$tm = New-Object System.Windows.Forms.Timer
$tm.Interval = 120
$tm.Add_Tick({
  try {
    $line = [System.IO.File]::ReadAllText($path)
    if ($line) {
      $p = $line.Split('|')
      $v = 0
      if ([int]::TryParse($p[0], [ref]$v)) {
        if ($v -lt 0) { $v = 0 }
        if ($v -gt 100) { $v = 100 }
        $bar.Value = $v
      }
      if ($p.Length -gt 1) { $s.Text = $p[1] }
    }
  } catch {}
})
$tm.Start()
[void]$f.ShowDialog()
"""


class Progress:
    """后台进度窗口：PowerShell + WinForms（无第三方依赖）。

    拿不到窗口也不影响安装，只是少一层视觉反馈。
    """

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._file = Path(os.environ.get("TEMP", ".")) / "ferry-install-progress.txt"
        try:
            self._file.write_text("0|准备中…", encoding="utf-8")
        except Exception:
            pass

    def start(self) -> None:
        try:
            script = _progress_window_script()
            encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
            env = dict(os.environ)
            env["FERRY_PROGRESS"] = str(self._file)
            self._proc = subprocess.Popen(
                [
                    "powershell", "-NoProfile", "-NonInteractive",
                    "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
                    "-EncodedCommand", encoded,
                ],
                env=env,
                creationflags=NO_WINDOW,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            log("progress window started")
        except Exception as exc:
            log(f"progress window unavailable: {exc!r}")

    def update(self, percent: int, text: str) -> None:
        try:
            self._file.write_text(f"{percent}|{text}", encoding="utf-8")
        except Exception:
            pass

    def stop(self) -> None:
        self.update(100, "完成")
        proc = self._proc
        if proc is None:
            return
        try:
            time.sleep(0.25)
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        self._proc = None


# --------------------------------------------------------------------- 进程处理
def _ferry_pids() -> list[str]:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Ferry.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW,
        ).stdout
    except Exception:
        return []
    pids = []
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 2 and parts[0].lower().startswith("ferry.exe"):
            pids.append(parts[1])
    return pids


def stop_running() -> bool:
    """让正在运行的 Ferry 退出。成功（或本来就没运行）返回 True。"""
    if not _ferry_pids():
        return True
    log("ferry is running, requesting exit")
    subprocess.run(["taskkill", "/IM", "Ferry.exe"], capture_output=True,
                   timeout=10, creationflags=NO_WINDOW)
    for _ in range(20):  # 最多等 10 秒优雅退出
        if not _ferry_pids():
            log("ferry exited gracefully")
            return True
        time.sleep(0.5)
    log("graceful exit timed out, force killing")
    subprocess.run(["taskkill", "/IM", "Ferry.exe", "/F"], capture_output=True,
                   timeout=10, creationflags=NO_WINDOW)
    for _ in range(20):
        if not _ferry_pids():
            log("ferry killed")
            return True
        time.sleep(0.5)
    log("ferry still running after force kill")
    return False


# --------------------------------------------------------------------- 安装核心
def _payload_version(zf: zipfile.ZipFile) -> str:
    try:
        return zf.read("version.txt").decode("utf-8").strip()
    except Exception:
        return "未知版本"


def extract_to_staging(staging: Path, progress: Progress) -> None:
    payload = resource("ferry-app.zip")
    with zipfile.ZipFile(payload) as archive:
        infos = [i for i in archive.infolist() if not i.is_dir()]
        total = len(infos) or 1
        for index, info in enumerate(infos, 1):
            archive.extract(info, staging)
            if index % 10 == 0 or index == total:
                progress.update(
                    int(index * 100 / total),
                    f"正在解压（{index}/{total}）",
                )
    log(f"extracted {len(infos)} files to {staging}")


def verify(staging: Path) -> str:
    """返回空字符串表示通过，否则返回失败原因。"""
    for name in REQUIRED_FILES:
        path = staging / name
        if not path.exists():
            return f"缺少关键文件 {name}（可能被安全软件拦截）"
        if path.stat().st_size <= 0:
            return f"关键文件 {name} 为空（解压不完整）"
    count = sum(1 for _ in staging.rglob("*") if _.is_file())
    if count < MIN_FILE_COUNT:
        return f"解压出的文件过少（{count} 个），安装包可能不完整"
    log(f"verify ok: {count} files")
    return ""


def _rmdir(path: Path) -> None:
    try:
        shutil.rmtree(path, ignore_errors=True)
    except Exception:
        pass


def install(progress: Progress, target: Path | None = None) -> tuple[bool, str]:
    payload = resource("ferry-app.zip")
    if not payload.exists():
        return False, f"安装包缺少 payload：{payload}"

    target = target or target_dir()
    invalid = validate_target_dir(target)
    if invalid:
        return False, invalid
    parent = target.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, f"无法创建目标目录（权限不足或路径无效）：{exc}"
    staging = parent / f"{target.name}.new"
    backup = parent / f"{target.name}.bak"

    # 1) 清场地：上一次失败留下的临时/备份目录
    _rmdir(staging)
    if backup.exists():
        _rmdir(backup)

    # 2) 解压到临时目录（不碰现有安装）
    progress.update(1, "正在准备…")
    staging.mkdir(parents=True, exist_ok=True)
    try:
        extract_to_staging(staging, progress)
    except Exception as exc:
        log(f"extract failed: {exc!r}")
        _rmdir(staging)
        return False, f"解压失败：{exc}"

    # 3) 校验，不通过就不替换现有版本
    problem = verify(staging)
    if problem:
        log(f"verify failed: {problem}")
        _rmdir(staging)
        return False, f"{problem}\n\n请把安装目录加入安全软件白名单后重试。"

    # 4) 替换：旧目录先改名做备份，再启用新目录
    progress.update(96, "正在替换旧版本…")
    moved_old = False
    if target.exists():
        try:
            target.rename(backup)
            moved_old = True
            log("old install moved to backup")
        except Exception as exc:
            log(f"backup rename failed: {exc!r}")
            _rmdir(staging)
            return False, f"无法替换旧版本（文件被占用？）：{exc}\n\n请完全退出 Ferry 后重试。"

    try:
        staging.rename(target)
        log("staging promoted to target")
    except Exception as exc:
        log(f"promote failed: {exc!r}")
        if moved_old:
            try:
                backup.rename(target)
                log("rolled back to previous version")
            except Exception as rollback_exc:
                log(f"rollback failed: {rollback_exc!r}")
        _rmdir(staging)
        return False, f"安装目录替换失败：{exc}\n\n已尝试回滚到上一版本。"

    _write_uninstall(target)
    if os.environ.get("FERRY_INSTALL_DRY") != "1":  # 自动化验证时跳过系统集成
        _shortcuts(target)
        _register(target)

    # 5) 清理备份（失败也不要紧，下次安装会再清）
    progress.update(99, "正在清理…")
    _rmdir(backup)
    return True, ""


# --------------------------------------------------------------------- 系统集成
def _write_uninstall(target: Path) -> None:
    try:
        (target / "uninstall.cmd").write_text(
            "@echo off\r\n"
            "taskkill /IM Ferry.exe /F >nul 2>&1\r\n"
            "timeout /t 2 /nobreak >nul\r\n"
            'reg delete HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Ferry /f >nul 2>&1\r\n'
            "powershell -NoProfile -Command \"Remove-Item (New-Object -ComObject WScript.Shell)"
            ".SpecialFolders('Desktop')+'\\Ferry.lnk' -ErrorAction SilentlyContinue\"\r\n"
            'rmdir /S /Q "%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Ferry" >nul 2>&1\r\n'
            'start "" /min cmd /c "timeout /t 2 >nul & rd /s /q \\"%~dp0\\""\r\n',
            encoding="ascii",
            errors="ignore",
        )
    except Exception as exc:
        log(f"uninstall.cmd failed: {exc!r}")


def _shortcuts(target: Path) -> None:
    safe_target = str(target).replace("'", "''")
    script = (
        "$ws = New-Object -ComObject WScript.Shell\n"
        "$desktop = $ws.SpecialFolders('Desktop')\n"
        f"$sc = $ws.CreateShortcut($desktop + '\\{APP_NAME}.lnk')\n"
        f"$sc.TargetPath = '{safe_target}\\Ferry.exe'\n"
        f"$sc.WorkingDirectory = '{safe_target}'\n"
        "$sc.Save()\n"
        f"$sm = $env:APPDATA + '\\Microsoft\\Windows\\Start Menu\\Programs\\{APP_NAME}'\n"
        "New-Item -ItemType Directory -Force $sm | Out-Null\n"
        "$sc2 = $ws.CreateShortcut($sm + '\\Ferry.lnk')\n"
        f"$sc2.TargetPath = '{safe_target}\\Ferry.exe'\n"
        f"$sc2.WorkingDirectory = '{safe_target}'\n"
        "$sc2.Save()\n"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
            creationflags=NO_WINDOW, check=False, timeout=30,
        )
    except Exception as exc:
        log(f"shortcuts failed: {exc!r}")


def _installed_version(target: Path) -> str:
    try:
        return (target / "version.txt").read_text("utf-8").strip() or "unknown"
    except OSError:
        return "unknown"


def _register(target: Path) -> None:
    try:
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Ferry"
        key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path)
        values = {
            "DisplayName": f"{APP_NAME} - Segmented Downloader",
            "DisplayVersion": _installed_version(target),
            "Publisher": APP_NAME,
            "InstallLocation": str(target),
            "DisplayIcon": str(target / "Ferry.exe"),
            "UninstallString": f'cmd /c "{target}\\uninstall.cmd"',
            "NoModify": 1,
            "NoRepair": 1,
        }
        for name, value in values.items():
            kind = winreg.REG_SZ if isinstance(value, str) else winreg.REG_DWORD
            winreg.SetValueEx(key, name, 0, kind, value)
        winreg.CloseKey(key)
    except Exception as exc:
        log(f"register failed: {exc!r}")


# --------------------------------------------------------------------- 入口
def main() -> int:
    silent = any(arg.lower() in ("/s", "--silent", "/silent") for arg in sys.argv[1:])
    log("=" * 60)
    log(f"installer started, silent={silent}, argv={sys.argv[1:]}")

    payload = resource("ferry-app.zip")
    if not payload.exists():
        log(f"missing payload: {payload}")
        alert("Ferry 安装程序", f"安装包损坏：缺少 ferry-app.zip。\n\n请重新下载安装包。")
        return 2

    with zipfile.ZipFile(payload) as zf:
        version = _payload_version(zf)
    target = target_dir()
    log(f"default_target={target} version={version}")

    if not silent:
        while True:
            picked = choose_install_dir(version, target)
            if picked is None:
                log("cancelled by user at welcome")
                return 0
            err = validate_target_dir(picked)
            if err:
                alert("安装路径无效", err, flags=0x30)
                target = picked
                continue
            target = picked
            break
    log(f"chosen_target={target}")

    if not stop_running():
        alert(
            "Ferry 安装程序",
            "Ferry 正在运行且无法自动关闭。\n\n"
            "请手动退出 Ferry（包括任务栏托盘图标）后重新运行安装包。",
        )
        return 3

    progress = Progress()
    if not silent:
        progress.start()

    ok, message = install(progress, target=target)
    progress.stop()

    if not ok:
        log(f"install failed: {message}")
        alert(
            "Ferry 安装失败",
            f"{message}\n\n"
            "上一版本已保留，不会影响继续使用。\n"
            f"详细日志：{log_path()}",
        )
        return 4

    log("install success")
    exe = target / "Ferry.exe"
    if os.environ.get("FERRY_INSTALL_DRY") == "1":
        log("dry run: skip launch")
        return 0
    if silent:
        subprocess.Popen([str(exe)], cwd=str(target), env=child_env())
        return 0

    launch = ask(
        f"Ferry {version} 安装完成",
        f"已安装到：\n{target}\n\n"
        "是否立即启动 Ferry？\n（选择「否」可稍后从桌面快捷方式启动）",
    )
    if launch:
        try:
            subprocess.Popen([str(exe)], cwd=str(target), env=child_env())
            log("launched after install")
        except Exception as exc:
            log(f"launch failed: {exc!r}")
            alert("Ferry 安装程序", f"启动失败：{exc}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # 任何未预料的异常都必须让用户看见
        import traceback

        log("fatal: " + traceback.format_exc())
        alert(
            "Ferry 安装程序出错",
            f"安装过程中出现未预期的错误：\n{type(exc).__name__}: {exc}\n\n"
            f"日志：{log_path()}",
        )
        sys.exit(5)
