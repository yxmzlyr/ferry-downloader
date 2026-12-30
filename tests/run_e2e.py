"""使用临时 SQLite、随机回环端口和本地测试源，验证真实 HTTP 服务及重启恢复。"""
from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"


def loopback_only(event, args):
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event == "socket.connect":
        host = args[1][0]
    else:
        return
    if host not in (HOST, "::1", b"127.0.0.1", b"::1"):
        raise OSError("Loopback test: external connections disabled")


@contextmanager
def running_service(et):
    from app.main import create_app

    # 从选端口到交给服务全程持有套接字，不能误连到用户已经启动的 Ferry。
    with socket.socket() as listener:
        listener.bind((HOST, 0))
        et.APP = f"http://{HOST}:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(create_app(), host=HOST, port=0, log_level="warning"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 20
            while not server.started:
                if not worker.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("测试服务启动失败")
                time.sleep(0.05)
            response, status = et.api("GET", "/api/system/health")
            assert response.status_code == 200 and status["ok"], status
            yield
        finally:
            server.should_exit = True
            worker.join(timeout=20)
            if worker.is_alive():
                raise RuntimeError("测试服务未能退出")


def start_partial_download(et):
    task = et.make_task(f"{et.FIX}/slow/restart.bin?size=1048576&rate=262144", connections=1)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        _, snap = et.api("GET", "/api/tasks/" + task["id"])
        if snap["status"] == "downloading" and 0 < snap["downloaded"] < snap["total"]:
            return snap
        time.sleep(0.05)
    raise AssertionError("重启前未观察到下载进度")


def resume_after_restart(et, before):
    path = "/api/tasks/" + before["id"]
    _, paused = et.api("GET", path)
    assert paused["status"] == "paused" and paused["downloaded"] >= before["downloaded"], paused
    response, _ = et.api("POST", path + "/resume")
    response.raise_for_status()
    done = et.wait_task(before["id"], timeout=20)
    assert done["status"] == "done", done
    assert Path(done["path"]).read_bytes() == et.payload(1048576)


def main():
    sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "server"), str(ROOT)]
    sys.addaudithook(loopback_only)
    with tempfile.TemporaryDirectory(prefix="ferry-e2e-") as tmp:
        base = Path(tmp)
        tempfile.tempdir = tmp
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR"):
            os.environ.pop(name, None)
            os.environ.pop(name.lower(), None)
        os.environ.update(
            FERRY_TEST_ROOT=tmp, FERRY_DATA_DIR=str(base / "app"), FERRY_CACHE_ROOT=str(base / "cache"),
            FERRY_TEST_ALLOW_LOCAL_URLS="1", NO_PROXY="*", FIXTURE_PORT="0",
        )
        import e2e_test as et
        import http_fixture_server as fix
        from app.config import DATA_DIR, FROZEN, ensure_dirs
        from app.store.db import Database
        from app.store.repo import SettingsRepo

        if FROZEN or DATA_DIR != base / "app" or et.BASE != base:
            raise RuntimeError("测试目录隔离失败")
        ensure_dirs()
        et.DOWNLOADS.mkdir()
        db = Database()
        try:
            SettingsRepo(db).patch({"download_dir": str(et.DOWNLOADS), "update_source": ""})
        finally:
            db.close()
        with fix.QuietThreadingHTTPServer((HOST, 0), fix.Handler) as fixture:
            fix.PORT = fixture.server_port
            et.FIX = f"http://{HOST}:{fix.PORT}"
            threading.Thread(target=fixture.serve_forever, daemon=True).start()
            try:
                with running_service(et):
                    partial = start_partial_download(et)
                with running_service(et):
                    et.check("重启后续传并逐字节校验", lambda: resume_after_restart(et, partial))
                    et.main()
            finally:
                et.client.close()
                fixture.shutdown()


if __name__ == "__main__":
    main()
