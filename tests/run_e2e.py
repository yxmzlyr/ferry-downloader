"""e2e 测试运行器：在进程内起 fixture 服务器 + Ferry 主服务，再跑 e2e_test。

沙箱会回收后台进程，所以两个服务必须与测试同生命周期，这里用线程+子进程管理。
用法：python tests/run_e2e.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "testdata"
sys.path.insert(0, str(ROOT / "tests"))

os.environ["FERRY_TEST_ROOT"] = str(BASE)
os.environ["FERRY_DATA_DIR"] = str(BASE / "app")
os.environ["FERRY_TEST_ALLOW_LOCAL_URLS"] = "1"

import http_fixture_server as fix  # noqa: E402

fixture = fix.QuietThreadingHTTPServer(("127.0.0.1", fix.PORT), fix.Handler)
threading.Thread(target=fixture.serve_forever, daemon=True).start()
print("fixture on", fix.PORT, flush=True)

_proxy_keys = ("http_proxy", "https_proxy", "all_proxy")
ferry_env = {k: v for k, v in os.environ.items() if k.lower() not in _proxy_keys}
ferry_env.update({"FERRY_DATA_DIR": str(BASE / "app"), "FERRY_TEST_ROOT": str(BASE), "FERRY_TEST_ALLOW_LOCAL_URLS": "1", "NO_PROXY": "127.0.0.1,localhost"})

ferry = subprocess.Popen(
    [
        str(ROOT / ".venv" / "Scripts" / "python.exe"), "-m", "uvicorn",
        "app.main:app", "--host", "127.0.0.1", "--port", "8899",
        "--log-level", "warning", "--app-dir", str(ROOT / "server"),
    ],
    env=ferry_env,
    cwd=str(ROOT),
)

import urllib.request  # noqa: E402

for _ in range(40):
    try:
        urllib.request.urlopen("http://127.0.0.1:8899/api/system/ping", timeout=1)
        break
    except Exception:
        time.sleep(0.5)
print("ferry ready", flush=True)

import e2e_test as et  # noqa: E402

try:
    et.main()
finally:
    ferry.terminate()
    fixture.shutdown()
