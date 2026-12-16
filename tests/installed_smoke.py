"""对已安装的 Ferry 做冒烟：冻结版接口、真实下载、界面创建/删除。"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

import sys
from pathlib import Path as _Path

ROOT = _Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cache_env import configure as configure_cache  # noqa: E402

configure_cache()

import httpx  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

APP = "http://127.0.0.1:8899"
FIX = "http://127.0.0.1:8901"
DIR = r"D:\DeepSeek\软件测试和完善\testdata\installed-check"
H = {"x-duocheng-client": "1"}
EXPECTED_VERSION = os.environ.get("FERRY_EXPECT_VERSION", "2.10.1")
BLOCK = bytes((i * 37 + 11) % 256 for i in range(65536))
passed, failed = [], []


def check(name, fn):
    try:
        fn()
    except Exception as exc:
        failed.append(f"{name}: {type(exc).__name__}: {exc}")
        print("FAIL", name, exc, flush=True)
    else:
        passed.append(name)
        print("PASS", name, flush=True)


def payload(size):
    return (BLOCK * (size // len(BLOCK) + 1))[:size]


def main():
    c = httpx.Client(base_url=APP, headers=H, timeout=60)
    # 清掉上一轮遗留文件，避免 unique_path 自动改名
    folder = Path(DIR)
    folder.mkdir(parents=True, exist_ok=True)
    for item in folder.iterdir():
        if item.is_file():
            item.unlink()
    overview = c.get("/api/system/overview").json()
    print("installed version:", overview["version"])

    def test_version():
        assert overview["version"] == EXPECTED_VERSION, overview

    def test_api_download():
        for task in c.get("/api/tasks").json()["tasks"]:
            c.delete(f"/api/tasks/{task['id']}", params={"delete_file": "true"})
        size = 1024 * 1024
        expected = hashlib.sha256(payload(size)).hexdigest()
        response = c.post("/api/tasks", json={
            "url": f"{FIX}/file/installed.bin?size={size}",
            "directory": DIR, "connections": 4, "checksum_type": "sha256",
            "checksum": expected,
        })
        assert response.status_code == 200, response.text
        task = response.json()
        deadline = time.time() + 60
        while time.time() < deadline:
            snap = c.get(f"/api/tasks/{task['id']}").json()
            if snap["status"] in ("done", "error"):
                break
            time.sleep(0.3)
        assert snap["status"] == "done", snap
        path = snap["path"]
        digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
        assert digest == expected
        import os
        os.unlink(path)
        c.delete(f"/api/tasks/{task['id']}")

    with sync_playwright() as p:
        browser = None
        for ch in ("chromium", "msedge", "chrome"):
            try:
                browser = p.chromium.launch(headless=True, channel=ch)
                break
            except Exception:
                continue
        if browser is None:
            raise RuntimeError("未找到可用的 Chromium / Edge / Chrome 浏览器")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(APP, wait_until="networkidle")
        page.wait_for_selector(".live.on", timeout=10000)

        def test_ui_create_and_delete():
            # 界面任务落在软件设置的下载目录，用带时间戳的文件名避免同名自动改名
            import time as _time

            name = f"installed-ui-{int(_time.time())}.bin"
            page.fill(".composer textarea", f"{FIX}/file/{name}?size=524288")
            page.press(".composer textarea", "Enter")
            page.wait_for_selector(".preview", timeout=15000)
            page.click(".composer .submit")
            page.wait_for_function(
                """(name) => [...document.querySelectorAll('.row')].some(
                    r => r.innerText.includes(name) && r.innerText.includes('已完成'))""",
                arg=name,
                timeout=30000,
            )
            row = page.locator(".row", has_text=name).first
            row.hover()
            row.locator("button[title='移除任务']").click()
            row.locator("button[title='再次点击确认移除']").click()
            page.wait_for_selector(".row", state="detached", timeout=8000)
            assert c.get("/api/tasks").json()["stats"]["total"] == 0
            download_dir = Path(c.get("/api/settings").json()["download_dir"])
            for item in download_dir.glob("installed-ui-*.bin"):
                item.unlink()

        def test_settings_dialog():
            page.click(".settings")
            page.wait_for_selector(".sheet", timeout=5000)
            assert "偏好设置" in page.locator(".sheet").inner_text()
            page.keyboard.press("Escape")
            page.wait_for_selector(".sheet", state="detached", timeout=5000)

        def test_no_errors():
            assert not errors, errors

        page.screenshot(path=r"D:\DeepSeek\软件测试和完善\testdata\shots\installed-home.png")
        for name, fn in [
            ("冻结版版本号", test_version),
            ("冻结版多连接下载", test_api_download),
            ("冻结版界面创建/删除", test_ui_create_and_delete),
            ("冻结版设置弹窗", test_settings_dialog),
            ("冻结版无 JS 异常", test_no_errors),
        ]:
            check(name, fn)
        browser.close()
    c.close()
    print(f"===== {len(passed)} passed, {len(failed)} failed =====")
    for item in failed:
        print(" -", item)
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
