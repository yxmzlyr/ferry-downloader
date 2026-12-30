"""桌面入口：拉起本地服务 + 原生窗口（WebView2）。打包后双击即用。

性能要点：
- 窗口先于服务创建（加载页秒开），服务就绪后再切到应用页面；
- create_app / libtorrent 都在服务线程里才加载，不挡窗口出现；
- 拖拽走 Win32 原生模态循环（WM_NCLBUTTONDOWN + HTCAPTION），不逐事件过 JS 桥。
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(BASE / "server"))

# 双击 / ShellExecute 启动时没有标准句柄，windowed 模式下 stdout/stderr 为 None，
# uvicorn 配置日志格式化器时调用 isatty() 会直接崩溃 —— 先补上空设备。
for _stream_name in ("stdout", "stderr"):
    if getattr(sys, _stream_name) is None:
        setattr(sys, _stream_name, open(os.devnull, "w", encoding="utf-8"))

import uvicorn  # noqa: E402

from app.config import APP_NAME, DATA_DIR, FROZEN, prepare_directory  # noqa: E402

PREFERRED_PORT = 8899

# 诊断开关：设置 FERRY_STACK_DUMP=1 后，卡住 8 秒就会把所有线程栈写进
# D:////Ferry数据////stacks.log，用来定位「整个进程没响应」到底卡在哪一行。
if os.environ.get("FERRY_STACK_DUMP") == "1":
    import faulthandler as _faulthandler

    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        _STACK_FILE = open(DATA_DIR / "stacks.log", "w", encoding="utf-8")
        _faulthandler.dump_traceback_later(8, repeat=True, file=_STACK_FILE)
    except Exception:
        pass

LOADING_HTML = """<!doctype html><html><head><meta charset="utf-8"><style>
html,body{height:100%;width:100%;margin:0;background:transparent!important;color:#f1f5f9;
overflow:hidden;box-sizing:border-box;font-family:'Segoe UI','Microsoft YaHei',sans-serif}
body{padding:20px 22px 26px 22px}
.stage{height:100%;width:100%;display:grid;place-items:center;padding:24px;box-sizing:border-box;
border-radius:10px;border:1px solid rgba(255,255,255,.16);
box-shadow:0 5px 14px -3px rgba(0,0,0,.42),0 2px 5px -1px rgba(0,0,0,.28);overflow:hidden;
background:radial-gradient(circle at 50% 42%,#0c1221 0%,#06070b 72%)}
.box{text-align:center;width:100%;max-width:520px}
.brand{font-size:22px;font-weight:600;letter-spacing:.34em;color:#f8fafc}
.sub{margin-top:12px;font-size:11px;letter-spacing:.2em;color:#94a3b8}
.tip{margin-top:8px;font-size:11px;color:#64748b;min-height:16px}
.spin{width:18px;height:18px;margin:22px auto 0;border-radius:50%;
border:2px solid rgba(255,255,255,.12);border-top-color:#bae6fd;
animation:go .8s linear infinite}
@keyframes go{to{transform:rotate(360deg)}}
.fail{display:none;text-align:left;background:#0c111d;border:1px solid rgba(255,255,255,.12);
border-radius:14px;padding:18px 20px;margin-top:22px}
.fail b{display:block;font-size:14px;margin-bottom:8px;color:#f8fafc}
.fail p{margin:0 0 8px;font-size:12.5px;line-height:1.85;color:#cbd5e1}
.fail pre{display:none;margin:10px 0 0;font-family:Consolas,monospace;font-size:11px;
line-height:1.7;color:#fca5a5;background:rgba(248,113,113,.08);border-radius:8px;
padding:8px 10px;max-height:160px;overflow:auto;white-space:pre-wrap;text-align:left}
.fail code{font-family:Consolas,monospace;font-size:11.5px;background:rgba(255,255,255,.07);
padding:1px 5px;border-radius:4px;word-break:break-all;color:#e2e8f0}
.acts{margin-top:14px}
.fail button{height:32px;padding:0 16px;border:1px solid #f8fafc;
border-radius:8px;background:#f8fafc;color:#04060b;font-size:12.5px;font-weight:600;cursor:pointer}
</style></head><body>
<div class="stage pywebview-drag-region"><div class="box">
  <div class="brand">FERRY</div>
  <div class="sub" id="sub">正在启动本地服务</div>
  <div class="tip" id="tip">通常 2–3 秒</div>
  <div class="spin" id="spin"></div>
  <div class="fail" id="fail">
    <b id="failTitle">本地服务没有启动</b>
    <p id="failText">启动过程中出错。</p>
    <pre id="failDetail"></pre>
    <p style="margin-top:12px">完整日志：<code>__LOG__</code></p>
    <div class="acts"><button id="retry" type="button">重试</button></div>
  </div>
</div></div>
<script>
// 跳转由页面自己发起，不经过宿主线程的同步调用（同步编组是历史卡死根因）。
// 服务起不来时，宿主会在同一端口回 503 + JSON，页面据此显示真实原因，
// 而不是无限转圈。
var base = 'http://127.0.0.1:__PORT__/';
var tries = 0;
var failed = false;
function $(id) { return document.getElementById(id); }
function setTip(t) { $('tip').textContent = t; }
function showFail(title, text, detail) {
  if (failed) return;
  failed = true;
  $('spin').style.display = 'none';
  $('tip').style.display = 'none';
  $('sub').textContent = '启动失败';
  $('failTitle').textContent = title || '本地服务没有启动';
  $('failText').textContent = text || '启动过程中出错，请查看日志。';
  if (detail) { $('failDetail').style.display = 'block'; $('failDetail').textContent = detail; }
  $('fail').style.display = 'block';
}
$('retry').onclick = function () {
  failed = false; tries = 0;
  $('fail').style.display = 'none';
  $('spin').style.display = 'block';
  $('tip').style.display = 'block';
  $('sub').textContent = '正在启动本地服务';
  setTip('正在重试…');
  boot();
};
function boot() {
  tries += 1;
  if (tries > 100) {
    showFail('本地服务启动超时',
      '等待超过 100 秒仍无响应。请点重试；若反复失败，请查看下方日志后重启软件。', '');
    return;
  }
  if (!failed && tries >= 5) setTip('正在等待服务就绪 · ' + Math.round(tries / 2) + 's');
  var ctrl = new AbortController();
  var timer = setTimeout(function () { ctrl.abort(); }, 1200);
  fetch(base + 'api/system/ping', { cache: 'no-store', signal: ctrl.signal })
    .then(function (r) {
      clearTimeout(timer);
      if (r.ok) { location.replace(base + '?desktop=1'); return; }
      if (r.status === 503) {
        return r.json().then(function (d) {
          showFail(d.title, d.message, d.detail);
        }).catch(function () { setTimeout(boot, 800); });
      }
      setTimeout(boot, 400);
    })
    .catch(function () { clearTimeout(timer); setTimeout(boot, 400); });
}
boot();
</script>
</body></html>"""


def free_port(preferred: int = PREFERRED_PORT) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            # Windows 的 SO_REUSEADDR 可能允许绑定另一个进程正在监听的端口。
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                sock.bind(("127.0.0.1", port))
                return sock.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("找不到可用端口")


def wait_ready(url: str, timeout: float = 30.0) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with opener.open(f"{url}api/system/ping", timeout=1) as response:
                if response.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.15)
    return False


class WindowApi:
    """自绘标题栏需要的窗口能力，供前端通过 window.pywebview.api 调用。"""

    def __init__(self) -> None:
        self._window = None
        self._maximized = False

    def _hwnd(self) -> int:
        """枚举本进程的可见顶层窗口。

        不再用 FindWindowW 按标题查：机器上可能残留同标题的僵尸窗口
        （上次异常退出留下的），按标题会拿到别人的窗口，后续样式/钩子全打偏。
        """
        if os.name != "nt":
            return 0
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            found: list[int] = []
            me = os.getpid()

            def on_window(hwnd, _lparam):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value != me:
                    return True
                # 顶层窗口才要：父窗口为空且足够大
                if user32.GetParent(hwnd):
                    return True
                rect = wintypes.RECT()
                if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    return True
                if rect.right - rect.left > 300:
                    found.append(hwnd)
                return True

            callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(on_window)
            user32.EnumWindows(callback, 0)
            return found[0] if found else 0
        except Exception:
            return 0

    def debug_log(self, message: str) -> bool:
        """前端 JS 异常回传通道。"""
        _bootlog(f"js: {message}")
        return True

    def minimize(self) -> bool:
        _bootlog("api: minimize")
        try:
            self._window.minimize()
            return True
        except Exception as exc:
            _bootlog(f"api: minimize failed {exc!r}")
            return False

    def is_maximized(self) -> bool:
        handle = self._hwnd()
        if not handle or os.name != "nt":
            return False
        try:
            import ctypes
            return bool(ctypes.windll.user32.IsZoomed(handle))
        except Exception:
            return False

    def get_corner_info(self) -> dict:
        zoomed = self.is_maximized()
        return {"mode": "gpu", "radius": 10, "maximized": zoomed}

    def toggle_maximize(self) -> bool:
        _bootlog("api: toggle_maximize")
        form = getattr(self._window, "native", None)
        if os.name == "nt" and form is not None:
            try:
                import System.Drawing as Drawing
                import System.Windows.Forms as WinForms
                from System import Action

                result = {"maximized": False}

                def _toggle_on_ui() -> None:
                    is_max = form.WindowState == WinForms.FormWindowState.Maximized
                    if is_max:
                        form.WindowState = WinForms.FormWindowState.Normal
                        result["maximized"] = False
                    else:
                        sc = WinForms.Screen.FromControl(form)
                        wa = sc.WorkingArea
                        bd = sc.Bounds
                        form.MaximizedBounds = Drawing.Rectangle(
                            wa.X - bd.X, wa.Y - bd.Y, wa.Width, wa.Height
                        )
                        form.WindowState = WinForms.FormWindowState.Maximized
                        result["maximized"] = True

                form.Invoke(Action(_toggle_on_ui))
                if not result["maximized"]:
                    _enable_dwm_per_pixel_alpha(self._window)
                return result["maximized"]
            except Exception as exc:
                _bootlog(f"toggle_maximize ui failed: {exc!r}")

        handle = self._hwnd()
        zoomed = False
        if handle:
            import ctypes

            zoomed = bool(ctypes.windll.user32.IsZoomed(handle))
        if zoomed:
            self._window.restore()
        else:
            self._window.maximize()
        return not zoomed

    def resize_window(self, edge: str) -> bool:
        """无 WS_THICKFRAME 的原生 8 向平滑缩放：彻底杜绝 WinForms 右/底白边与 GDI 锯齿。"""
        if os.name != "nt" or not edge:
            return False
        handle = self._hwnd()
        if not handle or self.is_maximized():
            return False
        edge = str(edge).lower()
        if edge not in ("n", "s", "e", "w", "nw", "ne", "sw", "se"):
            return False
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
            user32.SetWindowPos.argtypes = [
                wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, wintypes.UINT,
            ]

            dpi = 96
            if hasattr(user32, "GetDpiForWindow"):
                user32.GetDpiForWindow.argtypes = [wintypes.HWND]
                user32.GetDpiForWindow.restype = wintypes.UINT
                dpi = int(user32.GetDpiForWindow(handle)) or 96
            min_w = round(980 * dpi / 96)
            min_h = round(660 * dpi / 96)

            start_rect = wintypes.RECT()
            start_pt = wintypes.POINT()
            if not user32.GetWindowRect(handle, ctypes.byref(start_rect)):
                return False
            if not user32.GetCursorPos(ctypes.byref(start_pt)):
                return False

            x0, y0 = start_rect.left, start_rect.top
            r0, b0 = start_rect.right, start_rect.bottom
            w0, h0 = r0 - x0, b0 - y0

            cur = wintypes.POINT()
            last = (x0, y0, w0, h0)
            while user32.GetAsyncKeyState(0x01) & 0x8000:
                user32.GetCursorPos(ctypes.byref(cur))
                dx = cur.x - start_pt.x
                dy = cur.y - start_pt.y
                nx, ny, nw, nh = x0, y0, w0, h0
                if "e" in edge:
                    nw = max(min_w, w0 + dx)
                if "s" in edge:
                    nh = max(min_h, h0 + dy)
                if "w" in edge:
                    nw = max(min_w, w0 - dx)
                    nx = r0 - nw
                if "n" in edge:
                    nh = max(min_h, h0 - dy)
                    ny = b0 - nh
                nxt = (nx, ny, nw, nh)
                if nxt != last:
                    last = nxt
                    user32.SetWindowPos(handle, None, nx, ny, nw, nh, 0x0014)
                time.sleep(0.008)
            return True
        except Exception as exc:
            _bootlog(f"resize_window failed: {exc!r}")
            return False

    def drag_window(self) -> bool:
        """Win32 原生拖拽：把后续的移动循环整个交给系统，UI 线程零负担。

        关键：必须在 UI 线程上执行 ReleaseCapture + SendMessage——js_api 跑在
        pywebview 的工作线程，跨线程直接 SendMessage 释放不了 WebView2 的鼠标
        捕获，模态循环会静默失效。这里用 Form.Invoke 把动作编组回 UI 线程。
        """
        if os.name != "nt":
            return False
        handle = self._hwnd()
        if not handle:
            return False

        def _log(message: str) -> None:
            try:
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                with open(DATA_DIR / "boot.log", "a", encoding="utf-8") as fp:
                    fp.write(f"drag: {message}\n")
            except Exception:
                pass

        def _drag_on_ui() -> None:
            import ctypes

            user32 = ctypes.windll.user32
            user32.ReleaseCapture()
            user32.SendMessageW(handle, 0x00A1, 2, 0)  # WM_NCLBUTTONDOWN, HTCAPTION

        try:
            form = getattr(self._window, "native", None)
            if form is not None:
                from System import Action

                form.Invoke(Action(_drag_on_ui))
                _log(f"invoke ok, hwnd={handle}")
                return True
        except Exception as exc:
            _log(f"invoke failed: {exc!r}")
        # 兜底：跨线程投递（模态循环在 UI 线程的消息泵里跑）
        try:
            import ctypes

            ctypes.windll.user32.PostMessageW(handle, 0x00A1, 2, 0)
            _log(f"posted, hwnd={handle}")
            return True
        except Exception as exc:
            _log(f"post failed: {exc!r}")
            return False

    def close(self) -> bool:
        _bootlog("api: close")
        self._window.destroy()
        return True

    def pick_folder(self, initial: str = "") -> dict:
        """原生目录对话框（WebView2 弹出，不依赖 tkinter）。"""
        import webview

        init_dir = ""
        if initial:
            cand = Path(initial).expanduser()
            if cand.is_dir():
                init_dir = str(cand)
        try:
            chosen = self._window.create_file_dialog(
                webview.FileDialog.FOLDER,
                directory=init_dir,
                allow_multiple=False,
            )
        except Exception as exc:
            _bootlog(f"pick_folder failed: {exc!r}")
            return {"path": None}
        if chosen:
            return {"path": list(chosen)[0]}
        return {"path": None}

    def pick_file(self, initial: str = "", patterns: str = "*.json") -> dict:
        """原生文件对话框（用于导入更新源清单 / cookies.txt）。"""
        import webview

        folder = ""
        if initial:
            cand = Path(initial).expanduser()
            if cand.exists():
                folder = str(cand.parent if cand.is_file() else cand)
        raw_patterns = [p.strip() for p in patterns.split(";") if p.strip()] or ["*.json"]
        ftypes = [p if "(" in p else f"指定文件 ({p})" for p in raw_patterns]
        ftypes.append("所有文件 (*.*)")
        try:
            chosen = self._window.create_file_dialog(
                webview.FileDialog.OPEN,
                directory=folder,
                allow_multiple=False,
                file_types=tuple(ftypes),
            )
        except Exception as exc:
            _bootlog(f"pick_file failed: {exc!r}")
            return {"path": None}
        if chosen:
            return {"path": list(chosen)[0]}
        return {"path": None}

    def read_clipboard(self) -> dict:
        """直接通过 Win32 API 读取剪贴板文本，避免 WebView2 弹出权限确认框。"""
        return {"text": _read_windows_clipboard()}


def _read_windows_clipboard() -> str:
    if os.name != "nt":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = ctypes.c_void_p
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = wintypes.BOOL

        CF_UNICODETEXT = 13
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        if not user32.OpenClipboard(None):
            return ""
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr) or ""
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except Exception:
        return ""


# WndProc 回调必须常驻，否则被 GC 后窗口过程指针悬空直接崩溃
_WNDPROC_KEEPALIVE: list = []


_NC_FRAME_STATE: dict = {}


_CORNER_RADIUS_DIP = 14
# Win11 DWM 硬件圆角必须保留 WS_CAPTION | WS_THICKFRAME 样式位（标题栏由 WM_NCCALCSIZE=0 彻底隐藏）
_DWM_ROUND_STYLE_MASK = 0x00C70000  # WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX


def _init_win32_corner_prototypes() -> None:
    """为 64 位 Windows 显式声明 Win32/GDI/DWM 函数签名，防止 HRGN/HWND 64 位指针截断溢出。"""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    dwmapi = ctypes.windll.dwmapi

    gdi32.CreateRoundRectRgn.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ]
    gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL

    user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
    user32.SetWindowRgn.restype = ctypes.c_int
    user32.IsZoomed.argtypes = [wintypes.HWND]
    user32.IsZoomed.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    if hasattr(user32, "GetDpiForWindow"):
        user32.GetDpiForWindow.argtypes = [wintypes.HWND]
        user32.GetDpiForWindow.restype = wintypes.UINT

    dwmapi.DwmSetWindowAttribute.argtypes = [
        wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
    ]
    dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
    dwmapi.DwmExtendFrameIntoClientArea.argtypes = [wintypes.HWND, ctypes.c_void_p]
    dwmapi.DwmExtendFrameIntoClientArea.restype = ctypes.c_long


def _try_dwm_rounded_corners(handle: int) -> bool:
    """Windows 11 原生 DWM 硬件圆角 + 边框 + 阴影；返回 True 表示由 DWM 接管圆角。
    关键：pywebview frameless=True 会去掉 WS_CAPTION，而 Win11 DWM 必须有 WS_CAPTION
    才会真正把窗口裁成硬件抗锯齿圆角（标题栏已由 WM_NCCALCSIZE=0 完全隐藏）。
    """
    if os.name != "nt" or not handle:
        return False
    try:
        import ctypes

        _init_win32_corner_prototypes()
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi

        # 先尝试 Win11 属性 33（Win10 直接返回 E_INVALIDARG，不污染样式与玻璃底边）
        pref = ctypes.c_int(2)  # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
        hr = dwmapi.DwmSetWindowAttribute(handle, 33, ctypes.byref(pref), ctypes.sizeof(pref))
        if hr != 0:
            return False

        # Win11 确认支持：补齐 WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX，
        # 让 DWM 真正渲染硬件抗锯齿圆角与原生阴影，同时由 WM_NCCALCSIZE=0 吃掉非客户区。
        style = user32.GetWindowLongW(handle, -16)
        next_style = (style & ~0x80000000) | _DWM_ROUND_STYLE_MASK  # 清 WS_POPUP，补标准窗口位
        if next_style != style:
            user32.SetWindowLongW(handle, -16, next_style)

        # 再设一次属性 33 + 精致深空铂金 1px 原生边框色 (DWMWA_BORDER_COLOR = 34, COLORREF 0x00BBGGRR)
        dwmapi.DwmSetWindowAttribute(handle, 33, ctypes.byref(pref), ctypes.sizeof(pref))
        border_bgr = ctypes.c_uint32(0x004A3D34)  # #343D4A 低调暗铂金细边
        dwmapi.DwmSetWindowAttribute(handle, 34, ctypes.byref(border_bgr), ctypes.sizeof(border_bgr))

        class MARGINS(ctypes.Structure):
            _fields_ = [
                ("cxLeftWidth", ctypes.c_int),
                ("cxRightWidth", ctypes.c_int),
                ("cyTopHeight", ctypes.c_int),
                ("cyBottomHeight", ctypes.c_int),
            ]

        margins = MARGINS(0, 0, 0, 1)
        dwmapi.DwmExtendFrameIntoClientArea(handle, ctypes.byref(margins))
        return True
    except Exception as exc:
        _bootlog(f"dwm rounded corners failed: {exc!r}")
        return False


def _sync_win10_round_region(handle: int, state: dict, force: bool = False) -> None:
    """Windows 10 同步圆角裁剪：与 CSS 14px 外框严格 1:1 对齐，
    在 WM_WINDOWPOSCHANGED / WM_SIZE / WM_DPICHANGED 中同步更新，缩放不闪烁、不切边。
    """
    if os.name != "nt" or not handle or state.get("dwm_round"):
        return
    try:
        import ctypes
        from ctypes import wintypes

        _init_win32_corner_prototypes()
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        zoomed = bool(user32.IsZoomed(handle))

        wr = wintypes.RECT()
        if not user32.GetWindowRect(handle, ctypes.byref(wr)):
            return
        w = wr.right - wr.left
        h = wr.bottom - wr.top
        if w <= 0 or h <= 0:
            return

        dpi = 96
        try:
            dpi = int(user32.GetDpiForWindow(handle)) or 96
        except Exception:
            dpi = 96

        key = (w, h, zoomed, dpi)
        if not force and state.get("rgn_key") == key:
            return
        state["rgn_key"] = key

        if zoomed:
            user32.SetWindowRgn(handle, None, True)
            state["rgn_applied"] = False
            return

        radius = max(10, round(_CORNER_RADIUS_DIP * dpi / 96))
        diam = radius * 2
        # GDI CreateRoundRectRgn 右/下边界为开区间，必须 +1 才不会裁掉右侧/底部 1px 边框
        rgn = gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, diam, diam)
        if not rgn:
            return
        ok = user32.SetWindowRgn(handle, rgn, True)
        if ok:
            state["rgn_applied"] = True
        else:
            gdi32.DeleteObject(rgn)
    except Exception as exc:
        if not state.get("rgn_err_logged"):
            state["rgn_err_logged"] = True
            _bootlog(f"win10 round region failed: {exc!r}")


def _remove_nc_frame(handle: int) -> None:
    """WM_NCCALCSIZE 返回 0：非客户区归零——系统边框不再绘制，WS_THICKFRAME 的
    缩放热区保留。Win11 自动启用 DWM 硬件圆角；Win10 同步应用与 CSS 严格对齐的圆角裁剪。
    """
    if os.name != "nt" or not handle:
        return
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        WNDPROC = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )

        state = _NC_FRAME_STATE.setdefault(handle, {"prev": 0, "proc": None, "dwm_round": False, "rgn_key": None})

        # 64 位：不显式声明会把指针参数截断成 32 位，原窗口过程收到垃圾
        user32.CallWindowProcW.argtypes = [
            ctypes.c_void_p, wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t,
        ]
        user32.CallWindowProcW.restype = ctypes.c_ssize_t
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        def maximized_work_area(hwnd):
            """最大化时贴住工作区：不留边框时系统会把窗口撑到屏幕外 7px。"""
            monitor = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
            if not monitor:
                return None
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(MONITORINFO)
            if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                return None
            return info.rcWork

        def wndproc(hwnd, msg, wparam, lparam):
            try:
                if msg == 0x0083:  # WM_NCCALCSIZE：TRUE / FALSE 两条路径都要吃掉
                    # wParam=TRUE 时 lParam 是 NCCALCSIZE_PARAMS（首字段就是 RECT）
                    if wparam and user32.IsZoomed(hwnd):
                        area = maximized_work_area(hwnd)
                        if area is not None:
                            ctypes.cast(lparam, ctypes.POINTER(wintypes.RECT))[0] = area
                    return 0
                res = user32.CallWindowProcW(state["prev"], hwnd, msg, wparam, lparam)
                if msg in (0x0005, 0x0047, 0x0232, 0x02E0):
                    # WM_SIZE / WM_WINDOWPOSCHANGED / WM_EXITSIZEMOVE / WM_DPICHANGED
                    _sync_win10_round_region(hwnd, state)
                return res
            except Exception:
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        gwlp = -4  # GWLP_WNDPROC
        # 64 位指针必须显式声明为 c_ssize_t，否则默认按 32 位 int 转换直接溢出
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t

        proc = WNDPROC(wndproc)
        state["proc"] = proc
        state["prev"] = user32.GetWindowLongPtrW(handle, gwlp)
        _WNDPROC_KEEPALIVE.append(proc)
        user32.SetWindowLongPtrW(handle, gwlp, ctypes.cast(proc, ctypes.c_void_p).value or 0)
        state["dwm_round"] = _try_dwm_rounded_corners(handle)
        if not state["dwm_round"]:
            # Win10 关键：关闭 DWM 非客户区矩形框绘制（DWMWA_NCRENDERING_POLICY=2, DWMNCRP_DISABLED=1），
            # 彻底消除 WS_THICKFRAME 在圆角外残留的 1px 黑色直角 L 型边框，同时保留完整 8 向拖拽缩放。
            try:
                dwmapi = ctypes.windll.dwmapi
                policy = ctypes.c_int(1)
                dwmapi.DwmSetWindowAttribute(handle, 2, ctypes.byref(policy), ctypes.sizeof(policy))
            except Exception:
                pass
        user32.SetWindowPos(handle, None, 0, 0, 0, 0, 0x0027)  # FRAMECHANGED
        _sync_win10_round_region(handle, state, force=True)
        _bootlog(f"nc frame removed (WM_NCCALCSIZE hook, dwm_round={state['dwm_round']})")
    except Exception as exc:
        _bootlog(f"nc frame failed: {exc!r}")


def _guard_nc_frame(handle: int, seconds: float = 0.0) -> None:
    """守护非客户区钩子：被冲掉就重挂，客户区一旦缩水就强制重算。

    seconds=0 表示常驻（窗口销毁时自动退出）。
    """
    if os.name != "nt" or not handle:
        return
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        deadline = time.time() + seconds if seconds > 0 else float("inf")
        reapplied = 0
        fixed = 0
        thin = 0
        while time.time() < deadline:
            state = _NC_FRAME_STATE.get(handle)
            if not state or not state.get("proc"):
                break
            if not user32.IsWindow(handle):
                break
            ours = ctypes.cast(state["proc"], ctypes.c_void_p).value or 0
            current = user32.GetWindowLongPtrW(handle, -4)
            if current != ours:
                # 窗口过程被换掉了：把当前过程记成 prev，再把我们的挂回去
                state["prev"] = current
                user32.SetWindowLongPtrW(handle, -4, ours)
                user32.SetWindowPos(handle, None, 0, 0, 0, 0, 0x0027)  # FRAMECHANGED
                reapplied += 1
                _bootlog(f"nc frame hook re-installed #{reapplied}")
            else:
                # 顺手守住缩放热区：pywebview 也会把 WS_THICKFRAME / WS_CAPTION 冲掉
                style = user32.GetWindowLongW(handle, -16)
                required = _DWM_ROUND_STYLE_MASK if state.get("dwm_round") else 0x00040000
                if (style & required) != required:
                    next_style = (style & ~0x80000000) | required if state.get("dwm_round") else (style | required)
                    user32.SetWindowLongW(handle, -16, next_style)
                    user32.SetWindowPos(handle, None, 0, 0, 0, 0, 0x0027)
                    thin += 1
                    if thin <= 3:
                        _bootlog(f"window frame style kept alive #{thin}")
            if not state.get("dwm_round"):
                _sync_win10_round_region(handle, state)
            if not user32.IsZoomed(handle):
                # 最大化时窗口比客户区大一圈是正常的，只有非最大化才检查
                wr = wintypes.RECT()
                cr = wintypes.RECT()
                user32.GetWindowRect(handle, ctypes.byref(wr))
                user32.GetClientRect(handle, ctypes.byref(cr))
                if (wr.right - wr.left) != cr.right or (wr.bottom - wr.top) != cr.bottom:
                    user32.SetWindowPos(handle, None, 0, 0, 0, 0, 0x0027)
                    fixed += 1
                    if fixed <= 5:
                        _bootlog(
                            "nc frame recalc: window=%dx%d client=%dx%d"
                            % (wr.right - wr.left, wr.bottom - wr.top, cr.right, cr.bottom)
                        )
            time.sleep(1.5)
    except Exception as exc:
        _bootlog(f"nc frame guard failed: {exc!r}")


def _bootlog(message: str) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(DATA_DIR / "boot.log", "a", encoding="utf-8") as fp:
            fp.write(f"{time.strftime('%H:%M:%S')} {message}\n")
    except Exception:
        pass


def _native_alert(title: str, text: str) -> None:
    """原生提示框（不依赖 tkinter —— 打包环境里根本没有它）。"""
    if os.name != "nt":
        return
    try:
        import ctypes

        # MB_ICONERROR | MB_SETFOREGROUND | MB_TOPMOST
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x10 | 0x10000 | 0x40000)
    except Exception:
        pass


def _friendly_error(detail: str) -> str:
    """把异常栈翻成一句人能看懂的话。"""
    low = detail.lower()
    if "bindings._rust" in low or "_rust.pyd" in low or ("cryptography" in low and "no module named" in low):
        return (
            "解密组件（cryptography）不完整 —— 通常是被安全软件隔离，或更新时文件被占用。"
            "重新运行安装包即可修复；若反复出现，请把安装目录加入安全软件白名单。"
        )
    if "modulenotfounderror" in low or "no module named" in low:
        return "缺少运行组件。安装包可能不完整，或被安全软件拦截了部分文件。请重新运行安装包修复。"
    if "permissionerror" in low or "access is denied" in low:
        return "文件被占用或没有写入权限。请先完全退出 Ferry（含托盘），再重试。"
    if "address already in use" in low or "winerror 10048" in low:
        return "端口被其他程序占用。请关闭占用该端口的程序后重试。"
    if "database is locked" in low:
        return "数据库被上一个进程占用。请稍等几秒后重试。"
    if "out of memory" in low or "memoryerror" in low:
        return "内存不足。请关闭其他程序后重试。"
    return "启动过程中出现异常，详情见下方日志。"


def _write_startup_error(detail: str) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(DATA_DIR / "startup_error.log", "w", encoding="utf-8") as fp:
            fp.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\n{detail}")
    except Exception:
        pass


def _serve_startup_error(port: int, title: str, message: str, detail: str = "") -> None:
    """服务起不来时，在同一端口起一个极小的 HTTP 服务，把失败原因回给加载页。

    加载页本来就在轮询 /api/system/ping，这里返回 503 + JSON，页面就能把
    真实错误显示在窗口里，而不是无限转圈。
    """
    import json as _json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    payload = _json.dumps(
        {"title": title, "message": message, "detail": (detail or "")[-2000:]},
        ensure_ascii=False,
    ).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def _send(self, body: bytes, ctype: str) -> None:
            self.send_response(503)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/api/system/ping"):
                self._send(payload, "application/json; charset=utf-8")
            else:
                self._send(
                    "<meta charset='utf-8'><h2>Ferry 启动失败</h2>".encode("utf-8"),
                    "text/html; charset=utf-8",
                )

        def log_message(self, *args) -> None:  # 静音
            return

    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(
            target=httpd.serve_forever, name="startup-error", daemon=True
        ).start()
        _bootlog(f"startup error page on {port}: {title}")
    except Exception as exc:  # 端口也占不上时，退回原生提示框
        _bootlog(f"startup error page failed: {exc!r}")
        _native_alert(f"{APP_NAME} 启动失败", f"{title}\n\n{message}\n\n日志：{DATA_DIR / 'boot.log'}")


def _ensure_thickframe(handle: int, timeout: float = 20.0) -> None:
    """无边框窗口默认丢失缩放边缘，把 WS_THICKFRAME 挂回去并守护。

    pywebview 展示窗口后仍可能重设样式把该位冲掉（实测），所以在
    页面切换完成后的窗口期内持续确认；若被冲掉就再补。
    """
    if os.name != "nt" or not handle:
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32
        deadline = time.time() + timeout
        applied = 0
        while time.time() < deadline:
            if not user32.IsWindow(handle):
                break
            style = user32.GetWindowLongW(handle, -16)
            if not style & 0x00040000:  # WS_THICKFRAME
                user32.SetWindowLongW(handle, -16, style | 0x00040000)
                user32.SetWindowPos(handle, 0, 0, 0, 0, 0, 0x0027)
                applied += 1
                _bootlog(f"thickframe re-applied #{applied}")
            time.sleep(1.0)
    except Exception as exc:
        _bootlog(f"thickframe error: {exc!r}")


def _enable_dwm_per_pixel_alpha(window) -> bool:
    """开启 Chromium/Electron 同款 DWM 逐像素 32 位透明合成（Sheet of Glass）：
    pywebview 的 transparent=True 只设了 WebView2.DefaultBackgroundColor=Transparent，
    却把宿主 WinForms Form.BackColor 留成默认 #F0F0F0 浅灰，一拖动/重绘就会露出 14px 白框。
    把 Form.BackColor 设为 Color.Black（在 DWM 玻璃层中 RGB(0,0,0) 等价于 Alpha=0），
    配合 DwmExtendFrameIntoClientArea(-1,-1,-1,-1) 与空模糊区域 DwmEnableBlurBehindWindow，
    即可在 Win10 / Win11 下永久保持真正的逐像素透明抗锯齿与柔和阴影。
    """
    if os.name != "nt" or window is None:
        return False
    form = getattr(window, "native", None)
    if form is None:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        import System.Drawing as Drawing
        from System import Action

        class MARGINS(ctypes.Structure):
            _fields_ = [
                ("cxLeftWidth", ctypes.c_int),
                ("cxRightWidth", ctypes.c_int),
                ("cyTopHeight", ctypes.c_int),
                ("cyBottomHeight", ctypes.c_int),
            ]

        class DWM_BLURBEHIND(ctypes.Structure):
            _fields_ = [
                ("dwFlags", wintypes.DWORD),
                ("fEnable", wintypes.BOOL),
                ("hRgnBlur", wintypes.HRGN),
                ("fTransitionOnMaximized", wintypes.BOOL),
            ]

        gdi32 = ctypes.windll.gdi32
        dwmapi = ctypes.windll.dwmapi
        gdi32.CreateRectRgn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        gdi32.CreateRectRgn.restype = wintypes.HRGN
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        dwmapi.DwmExtendFrameIntoClientArea.argtypes = [wintypes.HWND, ctypes.POINTER(MARGINS)]
        dwmapi.DwmExtendFrameIntoClientArea.restype = ctypes.c_long
        dwmapi.DwmEnableBlurBehindWindow.argtypes = [wintypes.HWND, ctypes.POINTER(DWM_BLURBEHIND)]
        dwmapi.DwmEnableBlurBehindWindow.restype = ctypes.c_long
        dwmapi.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

        def _apply_on_ui() -> None:
            hwnd = int(form.Handle.ToInt64())
            if not hwnd:
                return
            form.BackColor = Drawing.Color.Black
            # 关掉 Win11 pywebview 默认写入的 Mica 背景（属性 38 = DWMSBT_NONE=1），防止浅色系统下发白
            try:
                none_backdrop = ctypes.c_int(1)
                dwmapi.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(none_backdrop), ctypes.sizeof(none_backdrop))
            except Exception:
                pass
            margins = MARGINS(-1, -1, -1, -1)
            dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))
            rgn = gdi32.CreateRectRgn(0, 0, -1, -1)
            if rgn:
                bb = DWM_BLURBEHIND(0x00000003, True, rgn, False)
                dwmapi.DwmEnableBlurBehindWindow(hwnd, ctypes.byref(bb))
                gdi32.DeleteObject(rgn)

        form.Invoke(Action(_apply_on_ui))
        return True
    except Exception as exc:
        _bootlog(f"dwm per-pixel alpha failed: {exc!r}")
        return False


def _after_start(window) -> None:
    _bootlog("gui started")
    _enable_dwm_per_pixel_alpha(window)


_MUTEX_KEEPALIVE: list = []


def _other_instance_window() -> tuple[int, int]:
    """找另一个 Ferry 实例的窗口及其进程号（排除自己）。"""
    if os.name != "nt":
        return 0, 0
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        me = os.getpid()
        found: list[tuple[int, int]] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def on_window(hwnd, _lparam):
            title = ctypes.create_unicode_buffer(64)
            user32.GetWindowTextW(hwnd, title, 64)
            if title.value != APP_NAME:
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value and pid.value != me:
                found.append((hwnd, pid.value))
            return True

        user32.EnumWindows(on_window, 0)
        return found[0] if found else (0, 0)
    except Exception:
        return 0, 0


def _window_responsive(handle: int, wait_ms: int = 600) -> bool:
    """窗口消息队列是否有响应：能回 WM_NULL 就算活着。"""
    if os.name != "nt" or not handle:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        result = ctypes.c_size_t()
        # SMTO_ABORTIFHUNG=0x0002
        ok = user32.SendMessageTimeoutW(
            handle, 0x0000, 0, 0, 0x0002, wait_ms, ctypes.byref(result)
        )
        return bool(ok)
    except Exception:
        return False


def _activate_existing() -> bool:
    """单实例保护：已有实例在跑时，唤起它并让当前进程退出。

    背景：短时间内重复启动会产生多个实例争抢同一 WebView2 用户数据目录和
    SQLite 数据库，轻则第二个实例静默退出，重则整窗卡死（Windows 报「没有响应」）。
    实测：连开三次，会有一个窗口 IsHungAppWindow=1。

    所以这里多做一件事：等 8 秒仍无响应的既有实例判定为卡死，直接结束它，
    让当前进程接管——否则用户会遇到「双击打不开、又杀不掉」的死局。
    """
    if os.name != "nt":
        return False
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        ERROR_ALREADY_EXISTS = 183
        mutex = kernel32.CreateMutexW(None, False, f"{APP_NAME}_单实例互斥")
        _MUTEX_KEEPALIVE.append(mutex)  # 句柄必须常驻，否则互斥体被释放
        if kernel32.GetLastError() != ERROR_ALREADY_EXISTS:
            return False

        handle, other_pid = _other_instance_window()
        if not handle:
            _bootlog("second launch: no window found, taking over")
            return False

        # 给正在启动的实例一点时间（首次启动要装钩子、载入页面）
        deadline = time.time() + 8.0
        while time.time() < deadline:
            if _window_responsive(handle, 500):
                try:
                    user32 = ctypes.windll.user32
                    user32.ShowWindow(handle, 9)  # SW_RESTORE
                    user32.SetForegroundWindow(handle)
                except Exception:
                    pass
                _bootlog(f"second launch: focus existing window pid={other_pid}")
                return True
            time.sleep(0.5)

        # 8 秒都不回消息 → 卡死了，杀掉让新实例接管
        _bootlog(f"second launch: pid={other_pid} unresponsive 8s, taking over")
        try:
            import subprocess as _sp

            _sp.run(
                ["taskkill", "/PID", str(other_pid), "/F"],
                capture_output=True,
                creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:
            _bootlog(f"kill hung instance failed: {exc!r}")
        time.sleep(1.5)  # 等 WebView2 与数据库句柄释放
        return False
    except Exception as exc:
        _bootlog(f"single-instance check failed: {exc!r}")
        return False


def _prepare_webview_cache() -> None:
    if os.environ.get("WEBVIEW2_USER_DATA_FOLDER"):
        return
    cache = DATA_DIR / "webview缓存"
    try:
        prepare_directory(cache)
    except (OSError, ValueError) as exc:
        _bootlog(f"WebView2 cache unavailable, using runtime default: {type(exc).__name__}")
        return
    os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(cache)


def main() -> None:
    if _activate_existing():
        return

    import webview

    _prepare_webview_cache()

    # 端口先定下来，直接写进加载页：页面自己轮询服务并跳转，
    # 启动路径上不再有任何 Control.Invoke 式的同步调用（那是卡死的根）。
    port = free_port()
    _bootlog(f"port reserved: {port}")

    api = WindowApi()
    api._window = webview.create_window(
        APP_NAME,
        html=LOADING_HTML.replace("__PORT__", str(port)).replace(
            "__LOG__", str(DATA_DIR / "boot.log").replace("\\", "/")
        ),
        width=1364,
        height=906,
        min_size=(980, 660),
        text_select=True,
        frameless=True,
        transparent=True,
        shadow=False,
        easy_drag=False,
        js_api=api,
    )

    holder: dict[str, object] = {}

    def run_server() -> None:
        started = time.time()
        # 服务线程里任何异常都必须落到 boot.log 并回给界面，否则线程静默死掉，
        # 用户只会看到「加载页无限转圈」——这正是之前最难定位的那类故障。
        for attempt in (1, 2):
            try:
                if os.environ.get("FERRY_FORCE_STARTUP_FAIL") == "1":
                    # 自检开关：人为触发启动失败，用来验证「错误可见」这条链路
                    raise RuntimeError("启动失败自检（FERRY_FORCE_STARTUP_FAIL=1）")
                from app.main import create_app  # 重导入留在服务线程，不挡窗口

                _bootlog(f"app imported in {time.time() - started:.1f}s")
                _bootlog(f"uvicorn starting on 127.0.0.1:{port}")
                server = uvicorn.Server(
                    uvicorn.Config(
                        create_app(),
                        host="127.0.0.1",
                        port=port,
                        log_level="warning",
                        access_log=False,
                        log_config={
                            "version": 1,
                            "disable_existing_loggers": False,
                            "formatters": {
                                "default": {
                                    "()": "uvicorn.logging.DefaultFormatter",
                                    "fmt": "%(message)s",
                                    "use_colors": False,
                                },
                            },
                            "handlers": {
                                "null": {
                                    "class": "logging.StreamHandler",
                                    "stream": "ext://sys.stdout",
                                },
                            },
                            "loggers": {
                                "uvicorn": {"handlers": ["null"], "level": "WARNING"},
                                "uvicorn.error": {"level": "WARNING"},
                            },
                        },
                    )
                )
                holder["server"] = server
                server.run()
                return
            except BaseException as exc:  # noqa: BLE001 - 线程顶层必须兜住
                detail = traceback.format_exc()
                _bootlog(f"server attempt {attempt} failed: {type(exc).__name__}: {exc}")
                _bootlog(detail)
                if attempt == 1:
                    # 冷启动时杀软扫描/磁盘瞬时占用很常见，等一会儿再来一次
                    time.sleep(1.5)
                    continue
                holder["error"] = detail
                _write_startup_error(detail)
                _serve_startup_error(
                    port,
                    "本地服务没有启动",
                    _friendly_error(detail),
                    detail,
                )

    worker = threading.Thread(target=run_server, name="uvicorn", daemon=True)
    worker.start()

    def polish_window() -> None:
        """只做窗口装饰（缩放热区 + 无边框），不碰页面导航。

        页面跳转由加载页自己的 JS 完成，所以这里即使某次调用变慢，
        也只是装饰晚一点生效，绝不会把整个窗口拖成「无响应」。
        """
        started = time.time()
        deadline = time.time() + 60
        while time.time() < deadline and not holder.get("server") and not holder.get("error"):
            time.sleep(0.05)
        if holder.get("error"):
            # 失败原因已经由 run_server 回给加载页，这里只记录
            _bootlog("startup: server failed, error shown in loading page")
            return
        if not holder.get("server"):
            _bootlog("startup: uvicorn server not created in 60s")
            _serve_startup_error(
                port,
                "本地服务启动超时",
                "等待 60 秒仍未完成启动。常见原因是安全软件正在扫描程序文件，"
                "或磁盘繁忙。请点重试；若反复出现，请把安装目录加入安全软件白名单。",
                f"boot.log 里最后一条记录与当前时间相差过大，请查看 {DATA_DIR / 'boot.log'}",
            )
            _native_alert(
                f"{APP_NAME} 启动超时",
                "本地服务 60 秒内没有启动。\n\n"
                "常见原因：安全软件扫描程序文件、磁盘繁忙。\n"
                f"日志：{DATA_DIR / 'boot.log'}",
            )
            return
        base = f"http://127.0.0.1:{port}/"
        if not wait_ready(base, timeout=20):
            _bootlog(f"startup: server not ready in {time.time() - started:.1f}s")
            return
        _bootlog(f"server ready in {time.time() - started:.1f}s (page switches itself)")
        # 采用与「账号管理器」完全一致的 WebView2 原生全透明抗锯齿渲染（transparent=True, shadow=False）：
        # 再次巩固 DWM Sheet-of-Glass 逐像素透明，彻底根除拖动/缩放/重绘后的 #F0F0F0 白框。
        _enable_dwm_per_pixel_alpha(api._window)
        _bootlog(f"polish: transparent GPU frame mode ready, hwnd={api._hwnd()}")

    threading.Thread(target=polish_window, name="window-polish", daemon=True).start()

    try:
        webview.start(_after_start, api._window)
    finally:
        server = holder.get("server")
        if server:
            server.should_exit = True
        if FROZEN:
            time.sleep(0.3)


if __name__ == "__main__":
    main()
