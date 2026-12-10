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


def target_dir() -> Path:
    # FERRY_INSTALL_DIR 供诊断/便携安装使用，正常安装不设置
    override = os.environ.get("FERRY_INSTALL_DIR")
    if override:
        return Path(override)
    return Path(os.environ["LOCALAPPDATA"]) / "Programs" / APP_NAME


def log_path() -> Path:
    # 放在程序目录外侧：即使安装失败、目录被回滚，日志也还在
    return Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Ferry-install.log"


_LOGFILE = None


def log(message: str) -> None:
    global _LOGFILE
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
    try:
        _LOGFILE = _LOGFILE or open(log_path(), "a", encoding="utf-8")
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


def install(progress: Progress) -> tuple[bool, str]:
    payload = resource("ferry-app.zip")
    if not payload.exists():
        return False, f"安装包缺少 payload：{payload}"

    target = target_dir()
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    staging = parent / f"{APP_NAME}.new"
    backup = parent / f"{APP_NAME}.bak"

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
    script = (
        "$ws = New-Object -ComObject WScript.Shell\n"
        "$desktop = $ws.SpecialFolders('Desktop')\n"
        f"$sc = $ws.CreateShortcut($desktop + '\\{APP_NAME}.lnk')\n"
        f"$sc.TargetPath = '{target}\\Ferry.exe'\n"
        f"$sc.WorkingDirectory = '{target}'\n"
        "$sc.Save()\n"
        f"$sm = $env:APPDATA + '\\Microsoft\\Windows\\Start Menu\\Programs\\{APP_NAME}'\n"
        "New-Item -ItemType Directory -Force $sm | Out-Null\n"
        "$sc2 = $ws.CreateShortcut($sm + '\\Ferry.lnk')\n"
        f"$sc2.TargetPath = '{target}\\Ferry.exe'\n"
        f"$sc2.WorkingDirectory = '{target}'\n"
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
    log(f"target={target} version={version}")

    if not silent:
        ok = ask(
            f"安装 Ferry {version}",
            f"即将把 Ferry {version} 安装到：\n{target}\n\n"
            "安装前会自动关闭正在运行的 Ferry，原有下载记录与设置会保留。\n\n"
            "现在开始安装吗？",
        )
        if not ok:
            log("cancelled by user at welcome")
            return 0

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

    ok, message = install(progress)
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
