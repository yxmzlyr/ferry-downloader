"""重构启动路径：加载页自跳转，宿主不再调用 load_url。"""
from pathlib import Path

p = Path(r"D:\多程下载器\desktop.py")
t = p.read_text(encoding="utf-8")

start_marker = "    api = WindowApi()"
end_marker = "    try:\n        webview.start(_after_start, api.window)"
i = t.index(start_marker)
j = t.index(end_marker)

new = '''    # 端口先定下来，直接写进加载页：页面自己轮询服务并跳转，
    # 启动路径上不再有任何 Control.Invoke 式的同步调用（那是卡死的根）。
    port = free_port()
    _bootlog(f"port reserved: {port}")

    api = WindowApi()
    api.window = webview.create_window(
        APP_NAME,
        html=LOADING_HTML.replace("__PORT__", str(port)),
        width=1320,
        height=860,
        min_size=(980, 660),
        background_color="#efece4",
        text_select=True,
        frameless=True,
        easy_drag=False,
        js_api=api,
    )

    holder: dict[str, uvicorn.Server] = {}

    def run_server() -> None:
        started = time.time()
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
                        "null": {"class": "logging.StreamHandler", "stream": "ext://sys.stdout"},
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

    worker = threading.Thread(target=run_server, name="uvicorn", daemon=True)
    worker.start()

    def polish_window() -> None:
        """只做窗口装饰（缩放热区 + 无边框），不碰页面导航。

        页面跳转由加载页自己的 JS 完成，所以这里即使某次调用变慢，
        也只是装饰晚一点生效，绝不会把整个窗口拖成「无响应」。
        """
        started = time.time()
        deadline = time.time() + 10
        while time.time() < deadline and not holder.get("server"):
            time.sleep(0.05)
        if not holder.get("server"):
            _bootlog("startup: uvicorn server never created")
            return
        base = f"http://127.0.0.1:{port}/"
        if not wait_ready(base, timeout=20):
            _bootlog(f"startup: server not ready in {time.time() - started:.1f}s")
            return
        _bootlog(f"server ready in {time.time() - started:.1f}s (page switches itself)")

        handle = api._hwnd()
        _ensure_thickframe(handle, 1.5)
        _remove_nc_frame(handle)
        threading.Thread(
            target=_guard_nc_frame, args=(handle,), name="nc-frame-guard", daemon=True
        ).start()

    threading.Thread(target=polish_window, name="window-polish", daemon=True).start()

'''

t = t[:i] + new + t[j:]
p.write_text(t, encoding="utf-8")
print("rewired ok")
