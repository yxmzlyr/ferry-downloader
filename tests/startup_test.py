"""验证启动修复：① 重复启动只留一个实例 ② 卡死实例被新实例接管。"""
import ctypes
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(r"D:\多程下载器")
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
LOG = ROOT / "data" / "boot.log"
u = ctypes.windll.user32


def ferry_windows():
    out = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, lp):
        t = ctypes.create_unicode_buffer(64)
        u.GetWindowTextW(h, t, 64)
        c = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(h, c, 128)
        if t.value == "Ferry" and c.value.startswith("WindowsForms") and u.IsWindowVisible(h):
            pid = wintypes.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            out.append((h, pid.value, bool(u.IsHungAppWindow(h))))
        return True

    u.EnumWindows(cb, 0)
    return out


def launch():
    return subprocess.Popen(
        [PY, "desktop.py"], cwd=str(ROOT),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def wait_marker(text, timeout=40):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            body = LOG.read_text(encoding="utf-8", errors="replace")
            if text in body:
                return True
        except Exception:
            pass
        time.sleep(0.8)
    return False


def suspend(pid):
    PROCESS_SUSPEND_RESUME = 0x0800
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_SUSPEND_RESUME, False, pid)
    if not handle:
        return False
    ctypes.windll.ntdll.NtSuspendProcess(handle)
    return True


if LOG.exists():
    LOG.unlink()

print("=== 场景 1：连续启动三次 ===")
p1 = launch()
print("  A ready:", wait_marker("nc frame removed", 60))
wins = ferry_windows()
print("  A 窗口:", wins)
time.sleep(2)

p2 = launch()
time.sleep(4)
print("  B 存活:", p2.poll() is None, "| 窗口数:", len(ferry_windows()))
p3 = launch()
time.sleep(4)
print("  C 存活:", p3.poll() is None, "| 窗口数:", len(ferry_windows()))

print("=== 场景 2：挂起 A 模拟卡死，再启动 D ===")
target = ferry_windows()[0][1]
print("  挂起 pid:", target, "->", suspend(target))
time.sleep(1.5)
before = len(LOG.read_text(encoding="utf-8", errors="replace"))
p4 = launch()
time.sleep(13)
body = LOG.read_text(encoding="utf-8", errors="replace")[before:]
print("  D 期间日志:")
for line in body.strip().splitlines()[-8:]:
    print("   ", line)
alive = [w for w in ferry_windows() if not w[2]]
print("  最终窗口:", ferry_windows(), "| 非卡死窗口数:", len(alive))
for p in (p1, p2, p3, p4):
    if p.poll() is None:
        p.kill()
