"""Ferry 端到端验收测试：直接驱动本地服务，覆盖直链/无 Range/HLS/RSS/更新/队列。"""
from __future__ import annotations

import hashlib
import json
import os
import time
import zipfile
from pathlib import Path

import httpx

# 仅由隔离运行器绑定地址，避免清理任务时连接到用户已有的服务。
APP = ""
FIX = ""
BASE = Path(os.environ.get("FERRY_TEST_ROOT", "."))
DOWNLOADS = BASE / "downloads"
UPDATE = BASE / "update-src"
HEADERS = {"x-duocheng-client": "1"}
BLOCK = bytes((i * 37 + 11) % 256 for i in range(65536))

client = httpx.Client(timeout=60, trust_env=False)
passed: list[str] = []
failed: list[str] = []


def payload(size: int) -> bytes:
    return (BLOCK * (size // len(BLOCK) + 1))[:size]


def check(name: str, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        failed.append(f"{name}: {type(exc).__name__}: {exc}")
        print(f"FAIL {name}: {type(exc).__name__}: {exc}", flush=True)
    else:
        passed.append(name)
        print(f"PASS {name}", flush=True)


def api(method: str, path: str, **kwargs):
    response = client.request(method, APP + path, headers=HEADERS, **kwargs)
    try:
        body = response.json()
    except ValueError:
        body = response.text
    return response, body


def wait_task(task_id: str, timeout: float = 90, states=("done", "error", "paused", "cancelled")):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        _, snap = api("GET", f"/api/tasks/{task_id}")
        last = snap
        if snap.get("status") in states:
            return snap
        time.sleep(0.3)
    raise AssertionError(f"任务超时，最后状态：{last}")


def clean_tasks():
    _, snap = api("GET", "/api/tasks")
    for task in snap["tasks"]:
        api("DELETE", f"/api/tasks/{task['id']}?delete_file=true")


def make_task(url: str, **extra):
    body = {"url": url, "directory": str(DOWNLOADS), "start": True, **extra}
    response, data = api("POST", "/api/tasks", json=body)
    assert response.status_code == 200, f"创建任务失败 {response.status_code}: {data}"
    return data


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def test_probe():
    response, data = api("POST", "/api/probe", json={"url": f"{FIX}/file/report.bin?size=4194304"})
    assert response.status_code == 200, data
    assert data["kind"] == "http", data
    assert data["total"] == 4194304, data
    assert data["ranges"] is True, data
    assert data["filename"] == "report.bin", data
    assert data["suggested_connections"] >= 1


def test_download_multi():
    name = "multi.bin"
    size = 4 * 1024 * 1024
    expected = hashlib.sha256(payload(size)).hexdigest()
    task = make_task(f"{FIX}/file/{name}?size={size}", connections=4)
    snap = wait_task(task["id"])
    assert snap["status"] == "done", snap
    target = Path(snap["path"])
    assert target.exists(), target
    assert target.stat().st_size == size, target.stat().st_size
    assert sha256(target) == expected
    assert snap["downloaded"] == size
    target.unlink()


def test_download_norange():
    name = "norange.bin"
    size = 1024 * 1024
    expected = hashlib.sha256(payload(size)).hexdigest()
    response, probe = api("POST", "/api/probe", json={"url": f"{FIX}/norange/{name}?size={size}"})
    assert response.status_code == 200, probe
    assert probe["ranges"] is False, probe
    assert probe["suggested_connections"] == 1, probe
    task = make_task(f"{FIX}/norange/{name}?size={size}")
    snap = wait_task(task["id"])
    assert snap["status"] == "done", snap
    target = Path(snap["path"])
    assert sha256(target) == expected
    target.unlink()


def test_flaky_retry():
    size = 700000
    expected = hashlib.sha256(payload(size)).hexdigest()
    task = make_task(f"{FIX}/flaky/flaky.bin?size={size}&fail=2", connections=2)
    snap = wait_task(task["id"], timeout=90)
    assert snap["status"] == "done", snap
    assert sha256(Path(snap["path"])) == expected
    Path(snap["path"]).unlink()


def test_checksum_mismatch():
    size = 300000
    task = make_task(f"{FIX}/file/bad.bin?size={size}", checksum_type="sha256", checksum="00" * 32)
    snap = wait_task(task["id"])
    assert snap["status"] == "error", snap
    assert "校验" in (snap["error"] or ""), snap
    # 校验失败时最终路径不落地，实际落地为 .corrupt
    assert not (DOWNLOADS / "bad.bin").exists(), "不应留下校验失败的同名文件"
    candidates = list(DOWNLOADS.glob("bad*.corrupt"))
    assert candidates, "未找到 .corrupt 落地文件"
    for item in candidates:
        item.unlink()


def test_pause_resume():
    size = 2 * 1024 * 1024
    expected = hashlib.sha256(payload(size)).hexdigest()
    task = make_task(f"{FIX}/slow/slow.bin?size={size}&rate=262144")
    deadline = time.time() + 20
    while time.time() < deadline:
        _, snap = api("GET", f"/api/tasks/{task['id']}")
        if snap["status"] == "downloading" and snap["downloaded"] > 0:
            break
        time.sleep(0.2)
    else:
        raise AssertionError("任务未进入下载状态")
    response, paused = api("POST", f"/api/tasks/{task['id']}/pause")
    assert response.status_code == 200, paused
    assert paused["status"] == "paused", paused
    frozen = paused["downloaded"]
    time.sleep(1.0)
    _, again = api("GET", f"/api/tasks/{task['id']}")
    assert again["downloaded"] == frozen, (frozen, again["downloaded"])
    response, resumed = api("POST", f"/api/tasks/{task['id']}/resume")
    assert response.status_code == 200, resumed
    snap = wait_task(task["id"])
    assert snap["status"] == "done", snap
    target = Path(snap["path"])
    assert sha256(target) == expected
    target.unlink()


def test_speed_limit():
    size = 1536 * 1024
    api("PATCH", "/api/settings", json={"global_speed_limit": 300})
    try:
        started = time.time()
        task = make_task(f"{FIX}/slow/limited.bin?size={size}&rate=0")
        snap = wait_task(task["id"], timeout=60)
        elapsed = time.time() - started
        assert snap["status"] == "done", snap
        throughput = size / elapsed
        assert throughput <= 380 * 1024, f"限速未生效：{throughput / 1024:.0f} KB/s"
        assert elapsed >= 4.0, f"下载过快，限速可疑：{elapsed:.1f}s"
        Path(snap["path"]).unlink()
    finally:
        api("PATCH", "/api/settings", json={"global_speed_limit": 0})


def test_hls(encrypted: bool):
    n = 4
    name = "hlsenc" if encrypted else "hlsplain"
    query = f"n={n}&enc={1 if encrypted else 0}"
    response, probe = api("POST", "/api/probe", json={"url": f"{FIX}/hls/playlist.m3u8?{query}"})
    assert response.status_code == 200, probe
    assert probe["kind"] == "hls", probe
    assert probe["total"] == n, probe
    task = make_task(f"{FIX}/hls/playlist.m3u8?{query}", filename=f"{name}.ts")
    snap = wait_task(task["id"])
    assert snap["status"] == "done", snap
    target = Path(snap["path"])
    expected = b"".join(payload(100000 + i) for i in range(n))
    assert target.read_bytes() == expected, "HLS 拼接结果与源分片不一致"
    assert target.stat().st_size == len(expected)
    target.unlink()


def test_queued_pause():
    api("PATCH", "/api/settings", json={"max_concurrent_tasks": 1})
    try:
        blocker = make_task(f"{FIX}/slow/blocker.bin?size=1048576&rate=262144")
        deadline = time.time() + 15
        while time.time() < deadline:
            _, snap = api("GET", f"/api/tasks/{blocker['id']}")
            if snap["status"] == "downloading":
                break
            time.sleep(0.2)
        else:
            raise AssertionError("占位任务未开始")
        queued = make_task(f"{FIX}/file/queued.bin?size=524288")
        _, snap = api("GET", f"/api/tasks/{queued['id']}")
        assert snap["status"] == "queued", snap
        response, paused = api("POST", f"/api/tasks/{queued['id']}/pause")
        assert paused["status"] == "paused", paused
        wait_task(blocker["id"])
        time.sleep(1.2)  # 给调度器足够时间错误地启动它
        _, snap = api("GET", f"/api/tasks/{queued['id']}")
        assert snap["status"] == "paused", f"已暂停的排队任务被错误启动：{snap['status']}"
        assert snap["downloaded"] == 0, snap
        api("DELETE", f"/api/tasks/{queued['id']}")
        api("DELETE", f"/api/tasks/{blocker['id']}?delete_file=true")
    finally:
        api("PATCH", "/api/settings", json={"max_concurrent_tasks": 3})


def test_disposition_name():
    response, data = api("POST", "/api/probe", json={"url": f"{FIX}/file/x.bin?size=1000&disposition=1"})
    assert response.status_code == 200, data
    assert data["filename"] == "报告 2026.bin", data


def _bump_version(base: str) -> str:
    """从当前 APP_VERSION 推导一个「更高」的版本号，避免测试随产品版本漂移。"""
    parts = base.split(".")
    try:
        parts[-1] = str(int(parts[-1]) + 1)
    except (ValueError, IndexError):
        parts.append("1")
    return ".".join(parts)


def test_update_flow():
    # 测试用「当前版本 +1」作为「新版本」，否则产品版本一升级，测试里写死的
    # 2.3.0 会被 _newer 判成旧版，导致 check 永远停在 idle（历史坑）。
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
    from app.config import APP_VERSION

    new_ver = _bump_version(APP_VERSION)
    old_ver = "1.0.0"

    UPDATE.mkdir(parents=True, exist_ok=True)
    app_dir = UPDATE / "payload-demo"
    app_dir.mkdir(exist_ok=True)
    (app_dir / "Ferry.exe").write_bytes(b"demo-exe")
    (app_dir / "version.txt").write_text(new_ver, encoding="utf-8")
    zip_path = UPDATE / f"ferry-{new_ver}.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        for item in app_dir.iterdir():
            archive.write(item, item.name)
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    old_zip = UPDATE / f"ferry-{old_ver}.zip"
    with zipfile.ZipFile(old_zip, "w") as archive:
        archive.writestr("Ferry.exe", b"old-exe")
    old_digest = hashlib.sha256(old_zip.read_bytes()).hexdigest()
    manifest = {
        "version": new_ver,
        "url": f"ferry-{new_ver}.zip",
        "sha256": digest,
        "notes": "测试新版本",
        "size": zip_path.stat().st_size,
        "versions": [
            {"version": new_ver, "url": f"ferry-{new_ver}.zip", "sha256": digest, "notes": "测试新版本"},
            {"version": old_ver, "url": f"ferry-{old_ver}.zip", "sha256": old_digest, "notes": "旧版本回退"},
        ],
    }
    manifest_path = UPDATE / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    response, imported = api("POST", "/api/update/import", json={"path": str(manifest_path)})
    assert response.status_code == 200 and imported.get("ok"), imported
    assert imported["latest"] == new_ver, imported

    response, status = api("POST", "/api/update/check")
    assert response.status_code == 200, status
    assert status["stage"] == "available", status
    assert status["latest"] == new_ver, status
    assert len(status["versions"]) == 2, status

    response, picked = api("POST", "/api/update/pick", json={"version": old_ver})
    assert response.status_code == 200 and picked["target"] == old_ver, picked
    response, downloaded = api("POST", "/api/update/download", json={})
    assert response.status_code == 200, downloaded
    assert downloaded["stage"] == "ready", downloaded
    payload_dir = BASE / "app" / "update" / "payload"
    assert (payload_dir / "Ferry.exe").read_bytes() == b"old-exe", "回退包未正确解包"

    response, applied = api("POST", "/api/update/apply")
    assert response.status_code == 200, applied
    assert "开发模式" in (applied.get("error") or ""), applied


def test_update_bad_sha():
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
    from app.config import APP_VERSION

    new_ver = _bump_version(APP_VERSION)
    manifest = json.loads((UPDATE / "manifest.json").read_text("utf-8"))
    manifest["sha256"] = "ff" * 32
    manifest["url"] = f"ferry-{new_ver}.zip"
    manifest["versions"][0]["sha256"] = "ff" * 32
    manifest["versions"][0]["url"] = f"ferry-{new_ver}.zip"
    bad = UPDATE / "bad-manifest.json"
    bad.write_text(json.dumps(manifest), encoding="utf-8")
    api("POST", "/api/update/import", json={"path": str(bad)})
    api("POST", "/api/update/check")
    api("POST", "/api/update/pick", json={"version": new_ver})
    response, status = api("POST", "/api/update/download", json={})
    assert response.status_code == 200, status
    assert status["stage"] == "error", status
    assert "校验" in (status["error"] or ""), status


def test_rss():
    response, sub = api("POST", "/api/subscriptions", json={
        "name": "fixture", "url": f"{FIX}/feed.xml",
        "directory": str(DOWNLOADS / "rss"), "keywords": "Ferry", "interval_min": 5,
    })
    assert response.status_code == 200, sub
    try:
        response, result = api("POST", f"/api/subscriptions/{sub['id']}/check")
        assert response.status_code == 200, result
        assert result["created"] == 0, "首次检查应只建立基线"
        response, subs = api("GET", "/api/subscriptions")
        mine = [item for item in subs if item["id"] == sub["id"]][0]
        assert mine["seen"] == 2, mine
        response, result = api("POST", f"/api/subscriptions/{sub['id']}/check")
        assert result["created"] == 0, "没有新条目时不应重复建任务"
    finally:
        api("DELETE", f"/api/subscriptions/{sub['id']}")


def test_hls_speed_limit():
    api("PATCH", "/api/settings", json={"global_speed_limit": 150})
    try:
        started = time.time()
        task = make_task(f"{FIX}/hls/playlist.m3u8?n=4&enc=0", filename="hlsspeed.ts")
        snap = wait_task(task["id"], timeout=60)
        elapsed = time.time() - started
        assert snap["status"] == "done", snap
        size = Path(snap["path"]).stat().st_size
        assert size > 300000, size
        throughput = size / elapsed
        assert throughput <= 220 * 1024, f"HLS 未受限速：{throughput / 1024:.0f} KB/s"
        assert elapsed >= 2.0, f"HLS 下载过快，限速可疑：{elapsed:.1f}s"
        Path(snap["path"]).unlink()
    finally:
        api("PATCH", "/api/settings", json={"global_speed_limit": 0})


def test_hls_network_error():
    response, body = api("POST", "/api/probe", json={"url": "http://127.0.0.1:1/secret.m3u8"})
    assert response.status_code == 400, (response.status_code, body)
    detail = body.get("detail") or ""
    # 正常是连接被拒（获取失败）；若跑测试的环境有透明代理/中间层，
    # 可能替这个端口回一个 HTTP 502 —— 两种都属于「能看懂的报错」，
    # 真正要守的是：绝不能把原始异常栈抛给用户。
    assert ("获取失败" in detail) or ("HTTP " in detail), detail
    assert "Traceback" not in detail, detail


def test_filename_traversal():
    size = 200000
    expected = hashlib.sha256(payload(size)).hexdigest()
    task = make_task(f"{FIX}/file/trav.bin?size={size}", filename=r"..\..\escape.bin")
    snap = wait_task(task["id"])
    assert snap["status"] == "done", snap
    target = Path(snap["path"])
    assert target.parent.resolve() == DOWNLOADS.resolve(), target
    assert sha256(target) == expected
    target.unlink()


def test_invalid_download_dir():
    bad = DOWNLOADS / "not-a-dir.txt"
    bad.write_text("x", encoding="utf-8")
    try:
        response, body = api("PATCH", "/api/settings", json={"download_dir": str(bad)})
        assert response.status_code == 400, (response.status_code, body)
    finally:
        bad.unlink()
        api("PATCH", "/api/settings", json={"download_dir": str(DOWNLOADS)})


def test_rss_seen_window():
    response, sub = api("POST", "/api/subscriptions", json={
        "name": "big-feed", "url": f"{FIX}/feed_big.xml",
        "directory": str(DOWNLOADS / "rss"), "keywords": "Big", "interval_min": 5,
    })
    assert response.status_code == 200, sub
    try:
        response, first = api("POST", f"/api/subscriptions/{sub['id']}/check")
        assert first["created"] == 0, "首次检查应只建立基线"
        response, second = api("POST", f"/api/subscriptions/{sub['id']}/check")
        assert second["created"] == 0, f"大订阅的旧条目被当成新条目重复建任务：{second['created']}"
    finally:
        api("DELETE", f"/api/subscriptions/{sub['id']}")


def test_update_zip_slip():
    UPDATE.mkdir(parents=True, exist_ok=True)
    evil = UPDATE / "evil.zip"
    with zipfile.ZipFile(evil, "w") as archive:
        archive.writestr("../zip-slip.txt", b"pwned")
        archive.writestr("Ferry.exe", b"x")
    digest = hashlib.sha256(evil.read_bytes()).hexdigest()
    manifest = {
        "version": "9.9.9",
        "url": "evil.zip",
        "sha256": digest,
        "notes": "恶意路径测试",
    }
    path = UPDATE / "evil-manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    api("POST", "/api/update/import", json={"path": str(path)})
    api("POST", "/api/update/check")
    response, status = api("POST", "/api/update/download", json={})
    assert response.status_code == 200, status
    assert status["stage"] == "error", status
    assert "非法路径" in (status["error"] or ""), status
    assert not (BASE / "app" / "update" / "zip-slip.txt").exists(), "zip-slip 写出了暂存目录"
    assert not (BASE / "app" / "update-slip.txt").exists()


def test_api_guards():
    response = client.post(APP + "/api/tasks/x/pause")
    assert response.status_code == 403, response.status_code
    response, body = api("POST", "/api/tasks", json={"url": "ftp://example.com/a"})
    assert response.status_code == 422, (response.status_code, body)
    response, body = api("POST", "/api/tasks/notexist/pause")
    assert response.status_code == 404, (response.status_code, body)
    for bad_url in ("http://", "http://[::1", "notaurl"):
        response, body = api("POST", "/api/probe", json={"url": bad_url})
        assert response.status_code == 400, (bad_url, response.status_code, body)


def main():
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    clean_tasks()
    tests = [
        ("探测直链", test_probe),
        ("多连接下载+SHA256", test_download_multi),
        ("无 Range 回退", test_download_norange),
        ("失败重试", test_flaky_retry),
        ("校验失败落地", test_checksum_mismatch),
        ("暂停/继续断点", test_pause_resume),
        ("全局限速", test_speed_limit),
        ("HLS 明文拼接", lambda: test_hls(False)),
        ("HLS AES-128 解密", lambda: test_hls(True)),
        ("排队任务暂停不被启动", test_queued_pause),
        ("Content-Disposition 文件名", test_disposition_name),
        ("自更新检查/回退/解包", test_update_flow),
        ("自更新 sha256 校验", test_update_bad_sha),
        ("RSS 基线去重", test_rss),
        ("HLS 限速", test_hls_speed_limit),
        ("HLS 网络错误可读", test_hls_network_error),
        ("文件名路径穿越防护", test_filename_traversal),
        ("下载目录校验", test_invalid_download_dir),
        ("大订阅去重窗口", test_rss_seen_window),
        ("更新包 zip-slip 防护", test_update_zip_slip),
        ("接口防护", test_api_guards),
    ]
    for name, fn in tests:
        check(name, fn)
    clean_tasks()
    print(f"\n===== {len(passed)} passed, {len(failed)} failed =====")
    for item in failed:
        print(" -", item)
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    from run_e2e import main as run_isolated

    client.close()
    run_isolated()
