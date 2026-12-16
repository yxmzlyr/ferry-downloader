"""UI 测试运行器：在进程内起 fixture 服务器 + Ferry 主服务，再跑 ui_test。

避免手工开两个终端、也避免忘记设置 FERRY_DATA_DIR / cwd 导致后端导入失败。
用法：python tests/run_ui.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(os.environ.get("FERRY_UI_ROOT", r"D:\DeepSeek\软件测试和完善\testdata"))


def main() -> None:
    sys.path.insert(0, str(ROOT / "tests"))
    os.environ["FERRY_TEST_ROOT"] = str(BASE)
    os.environ["FERRY_DATA_DIR"] = str(BASE / "app")
    os.environ["FERRY_TEST_ALLOW_LOCAL_URLS"] = "1"

    import http_fixture_server as fix  # noqa: E402

    fixture = fix.QuietThreadingHTTPServer(("127.0.0.1", fix.PORT), fix.Handler)
    threading.Thread(target=fixture.serve_forever, daemon=True).start()
    print("fixture on", fix.PORT, flush=True)

    ferry = subprocess.Popen(
        [
            str(ROOT / ".venv" / "Scripts" / "python.exe"), "-m", "uvicorn",
            "app.main:app", "--host", "127.0.0.1", "--port", "8899",
            "--log-level", "warning", "--app-dir", str(ROOT / "server"),
        ],
        cwd=str(ROOT),
        env={**os.environ, "FERRY_DATA_DIR": str(BASE / "app"), "FERRY_TEST_ROOT": str(BASE), "NO_PROXY": "127.0.0.1,localhost"},
    )

    for _ in range(40):
        try:
            urllib.request.urlopen("http://127.0.0.1:8899/api/system/ping", timeout=1)
            break
        except Exception:
            time.sleep(0.5)
    print("ferry ready", flush=True)

    import ui_test as ut  # noqa: E402

    try:
        ut.main()
    finally:
        ferry.terminate()
        fixture.shutdown()


if __name__ == "__main__":
    main()
