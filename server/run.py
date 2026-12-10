"""启动入口：本地起服务并自动打开界面。"""
from __future__ import annotations

import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import uvicorn  # noqa: E402

HOST = "127.0.0.1"
PORT = int(os.environ.get("DUOCHENG_PORT", "8899"))
OPEN_BROWSER = "--no-browser" not in sys.argv


def _open_later() -> None:
    time.sleep(1.5)
    webbrowser.open(f"http://{HOST}:{PORT}/")


def main() -> None:
    if OPEN_BROWSER:
        threading.Thread(target=_open_later, daemon=True).start()
    uvicorn.run(
        "app.main:app",
        host=HOST,
        port=PORT,
        log_level="info",
        access_log=False,
        reload=False,
    )


if __name__ == "__main__":
    main()
