"""在安装目录副本上验证自更新 apply：替换文件 → 重启 → 标记落地。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

import httpx

APP = "http://127.0.0.1:8899"
H = {"x-duocheng-client": "1"}
BASE = Path(r"D:\DeepSeek\软件测试和完善\testdata")
INSTALL = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Ferry"
RUN = BASE / f"apply-run-{int(time.time())}"
COPY = RUN / "app"
DATA = RUN / "data"
EXPECTED_VERSION = os.environ.get("FERRY_EXPECT_VERSION", "2.2.2")


def wait_api(timeout=40, up=True):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            response = httpx.get(APP + "/api/system/overview", timeout=1)
            if up and response.status_code == 200:
                return response.json()
        except Exception:
            if not up:
                return True
        time.sleep(0.4)
    return None if up else False


def stop_via_api(client):
    try:
        client.post("/api/system/quit")
    except Exception:
        pass


def main():
    client = httpx.Client(base_url=APP, headers=H, timeout=30)
    print("stopping installed app ...", flush=True)
    stop_via_api(client)
    assert wait_api(up=False), "安装版未退出"

    COPY.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(INSTALL, COPY)
    DATA.mkdir(parents=True)

    env = dict(os.environ)
    env["FERRY_DATA_DIR"] = str(DATA)
    print("starting copied app ...", flush=True)
    proc = subprocess.Popen([str(COPY / "Ferry.exe")], cwd=str(COPY), env=env)
    overview = wait_api(timeout=40)
    assert overview and overview["version"] == EXPECTED_VERSION, overview
    print("copied app ready:", overview["version"], flush=True)

    payload = BASE / "apply-src"
    if payload.exists():
        shutil.rmtree(payload)
    payload.mkdir(parents=True)
    shutil.copyfile(COPY / "Ferry.exe", payload / "Ferry.exe")
    (payload / "version.txt").write_text("2.2.3", encoding="utf-8")
    (payload / "applied.marker").write_text("update applied", encoding="utf-8")
    zip_path = BASE / "apply-2.2.3.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for item in payload.iterdir():
            archive.write(item, item.name)
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    manifest_path = BASE / "apply-manifest.json"
    manifest_path.write_text(json.dumps({
        "version": "2.2.3", "url": zip_path.name, "sha256": digest,
        "notes": "apply 流程测试", "size": zip_path.stat().st_size,
    }), encoding="utf-8")

    result = client.post("/api/update/import", json={"path": str(manifest_path)}).json()
    assert result.get("ok"), result
    status = client.post("/api/update/check").json()
    assert status["stage"] == "available", status
    status = client.post("/api/update/download", json={}).json()
    assert status["stage"] == "ready", status
    print("update staged, applying ...", flush=True)
    status = client.post("/api/update/apply").json()
    assert status["stage"] == "applying", status

    marker = COPY / "applied.marker"
    deadline = time.time() + 90
    while time.time() < deadline:
        if marker.exists() and (COPY / "version.txt").read_text("utf-8") == "2.2.3":
            break
        time.sleep(0.5)
    assert marker.exists(), "apply 未落地标记文件"
    assert (COPY / "version.txt").read_text("utf-8") == "2.2.3"
    overview = wait_api(timeout=40)
    assert overview is not None, "更新后没有自动重启"
    print("apply ok, restarted:", overview["version"], flush=True)
    stop_via_api(httpx.Client(base_url=APP, headers=H, timeout=10))
    assert wait_api(up=False, timeout=20), "副本进程未退出"

    # 恢复安装版
    subprocess.Popen([str(INSTALL / "Ferry.exe")], cwd=str(INSTALL))
    overview = wait_api(timeout=40)
    assert overview and overview["version"] == EXPECTED_VERSION, overview
    print("installed app restored:", overview["version"], flush=True)
    print("APPLY TEST PASSED")


if __name__ == "__main__":
    main()
