"""Ferry 界面验收测试：Playwright 驱动真实 Chromium，覆盖创建/暂停/删除/设置/更新/订阅。"""
from __future__ import annotations

import json
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cache_env import configure as configure_cache  # noqa: E402

configure_cache()

import httpx  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

APP = "http://127.0.0.1:8899"
FIX = "http://127.0.0.1:8901"
BASE = Path(r"D:\DeepSeek\软件测试和完善\testdata")
SHOTS = BASE / "shots"
HEADERS = {"x-duocheng-client": "1"}
passed: list[str] = []
failed: list[str] = []


def check(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        failed.append(f"{name}: {type(exc).__name__}: {exc}")
        print(f"FAIL {name}: {type(exc).__name__}: {exc}", flush=True)
    else:
        passed.append(name)
        print(f"PASS {name}", flush=True)


def api():
    return httpx.Client(base_url=APP, headers=HEADERS, timeout=30, trust_env=False)


def clean_tasks(client):
    data = client.get("/api/tasks").json()
    for task in data["tasks"]:
        client.delete(f"/api/tasks/{task['id']}", params={"delete_file": "true"})


def make_manifest():
    src = BASE / "update-src"
    if not (src / "manifest.json").exists():
        # 工作区只放截图和下载产物；更新源夹具以项目 tests 目录为准，
        # 缺失时自动补齐，避免清理测试数据后整套界面测试失败。
        source = ROOT / "testdata" / "update-src"
        if not (source / "manifest.json").exists():
            raise FileNotFoundError(f"缺少更新源夹具：{source}")
        shutil.copytree(source, src, dirs_exist_ok=True)
    manifest = json.loads((src / "manifest.json").read_text("utf-8"))
    # 重新计算，避免前面测试改动过 zip
    import hashlib
    for row in manifest.get("versions", []):
        path = src / row["url"]
        if path.exists():
            row["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    path = src / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return path


def version_key(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", value))


def make_manifest_versions() -> list[str]:
    path = make_manifest()
    data = json.loads(path.read_text("utf-8"))
    return [str(row["version"]) for row in data.get("versions", [])]


def main():
    SHOTS.mkdir(parents=True, exist_ok=True)
    client = api()
    clean_tasks(client)
    for sub in client.get("/api/subscriptions").json():
        client.delete(f"/api/subscriptions/{sub['id']}")
    # 清掉上一轮遗留的文件，避免 unique_path 自动改名导致界面断言找不到原名
    (BASE / "downloads").mkdir(parents=True, exist_ok=True)
    for item in (BASE / "downloads").iterdir():
        if item.is_file():
            item.unlink()
    client.patch("/api/settings", json={
        "download_dir": str(BASE / "downloads"),
        "global_speed_limit": 0,
        "task_speed_limit": 0,
        "max_concurrent_tasks": 3,
    })
    console_errors: list[str] = []
    page_errors: list[str] = []

    with sync_playwright() as p:
        # headless_shell 在本机受管控环境下无法启动，优先完整 Chromium，缺失时回退系统 Edge/Chrome
        browser = None
        for ch in ("chromium", "msedge", "chrome"):
            try:
                browser = p.chromium.launch(headless=True, channel=ch)
                break
            except Exception:
                continue
        if browser is None:
            raise RuntimeError("未找到可用的 Chromium / Edge / Chrome 浏览器")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.goto(APP, wait_until="networkidle")
        page.wait_for_selector(".masthead h1")

        def shot(name):
            page.screenshot(path=str(SHOTS / name), full_page=False)

        def toast_text():
            page.wait_for_selector(".toast", timeout=8000)
            return page.locator(".toast").last.inner_text()

        def test_home():
            assert "全部任务" in page.locator(".masthead h1").inner_text()
            assert page.locator(".live.on").count() == 1, "SSE 未连接"
            assert "FERRY" in page.locator(".titlebar").inner_text()
            assert page.locator(".composer").count() == 1
            shot("01-home.png")

        def test_create():
            page.fill(".composer textarea", f"{FIX}/file/ui.bin?size=1048576")
            page.press(".composer textarea", "Enter")
            page.wait_for_selector(".preview", timeout=15000)
            assert "ui.bin" in page.locator(".preview .name").inner_text()
            shot("02-preview.png")
            page.click(".composer .submit")
            row = page.locator(".row", has_text="ui.bin").first
            row.wait_for(timeout=15000)
            page.wait_for_function(
                """() => [...document.querySelectorAll('.row')].some(
                    r => r.innerText.includes('ui.bin') && r.innerText.includes('已完成'))""",
                timeout=30000,
            )
            shot("03-done.png")
            assert client.get("/api/tasks").json()["stats"]["done"] >= 1

        def test_detail():
            page.locator(".row", has_text="ui.bin").first.click()
            page.wait_for_selector(".drawer", timeout=5000)
            assert "分段进度" in page.locator(".drawer").inner_text()
            shot("04-detail.png")
            page.click(".drawer .close")
            page.wait_for_selector(".drawer", state="detached", timeout=5000)

        def test_row_remove():
            row = page.locator(".row", has_text="ui.bin").first
            row.hover()
            row.locator("button[title='移除任务']").click()
            row.locator("button[title='再次点击确认移除']").click()
            page.wait_for_selector(".row", state="detached", timeout=8000)
            assert client.get("/api/tasks").json()["stats"]["total"] == 0, "列表删除未落到后端"

        def test_pause_resume():
            body = {
                "url": f"{FIX}/slow/ui-slow.bin?size=4194304&rate=524288",
                "directory": str(BASE / "downloads"), "connections": 1,
            }
            task = client.post("/api/tasks", json=body).json()
            row = page.locator(".row", has_text="ui-slow.bin").first
            row.wait_for(timeout=10000)
            page.wait_for_function(
                """() => [...document.querySelectorAll('.row')].some(
                    r => r.innerText.includes('ui-slow.bin') && r.innerText.includes('下载中'))""",
                timeout=20000,
            )
            row.hover()
            row.locator("button[title='暂停']").click()
            page.wait_for_function(
                """() => [...document.querySelectorAll('.row')].some(
                    r => r.innerText.includes('ui-slow.bin') && r.innerText.includes('已暂停'))""",
                timeout=15000,
            )
            frozen = client.get(f"/api/tasks/{task['id']}").json()["downloaded"]
            time.sleep(1.0)
            assert client.get(f"/api/tasks/{task['id']}").json()["downloaded"] == frozen
            shot("05-paused.png")
            row.hover()
            row.locator("button[title='继续']").click()
            page.wait_for_function(
                """() => [...document.querySelectorAll('.row')].some(
                    r => r.innerText.includes('ui-slow.bin') && r.innerText.includes('已完成'))""",
                timeout=60000,
            )
            client.delete(f"/api/tasks/{task['id']}", params={"delete_file": "true"})

        def open_settings():
            page.click(".settings")
            page.wait_for_selector(".sheet", timeout=5000)
            assert "偏好设置" in page.locator(".sheet").inner_text()

        def test_settings_save():
            open_settings()
            page.locator(".sheet .row", has_text="同时下载任务数").locator(".stepper").count()
            # 改一个可观察的设置并保存
            page.locator(".sheet .row", has_text="全局限速").locator("input").fill("256")
            page.get_by_role("button", name="保存设置").click()
            page.wait_for_selector(".sheet", state="detached", timeout=8000)
            assert client.get("/api/settings").json()["global_speed_limit"] == 256
            client.patch("/api/settings", json={"global_speed_limit": 0})
            time.sleep(0.6)  # 等 SSE 把新设置推回前端，避免下个弹窗带入旧值

        def test_update_panel():
            manifest = make_manifest()
            open_settings()
            source_row = page.locator(".sheet .row", has_text="更新源")
            source_row.locator("input").fill(str(manifest))
            page.get_by_role("button", name="保存设置").click()
            page.wait_for_selector(".sheet", state="detached", timeout=8000)

            open_settings()
            page.get_by_role("button", name="检查更新").click()
            page.wait_for_selector(".sheet select:not(.quark-sel)", timeout=15000)
            options = page.locator(".sheet select:not(.quark-sel) option").all_inner_texts()
            versions = make_manifest_versions()
            assert len(versions) >= 2, versions
            newer = max(versions, key=version_key)
            older = min(versions, key=version_key)
            assert any(newer in item for item in options), (newer, options)
            assert any(older in item for item in options), (older, options)
            page.locator(".sheet select:not(.quark-sel)").select_option(older)
            assert "回退" in page.locator(".sheet .row", has_text="目标版本").inner_text()
            shot("06-update.png")
            page.get_by_role("button", name=f"下载 {older}").click()
            page.get_by_role("button", name="重启并更新").wait_for(timeout=20000)
            page.get_by_role("button", name="重启并更新").click()
            text = toast_text()
            assert "开发模式" in text or "尚未就绪" in text, text
            # 关键：开发模式下点更新不能把软件退出
            time.sleep(1.5)
            assert client.get("/api/tasks").status_code == 200, "点击更新后服务被错误退出"
            page.keyboard.press("Escape")
            page.wait_for_selector(".sheet", state="detached", timeout=5000)
            client.patch("/api/settings", json={"global_speed_limit": 0, "task_speed_limit": 0})

        def test_subscriptions():
            page.locator(".nav-item", has_text="订阅").click()
            page.wait_for_selector(".subs", timeout=5000)
            page.get_by_role("button", name="新建订阅").first.click()
            page.wait_for_selector(".sheet", timeout=5000)
            inputs = page.locator(".sheet .form input")
            inputs.nth(0).fill(f"{FIX}/feed.xml")
            inputs.nth(1).fill("UI 订阅")
            inputs.nth(2).fill("Ferry")
            page.get_by_role("button", name="创建订阅").click()
            page.wait_for_selector(".card", timeout=8000)
            assert "UI 订阅" in page.locator(".card").first.inner_text()
            shot("07-subscriptions.png")
            page.locator(".card").first.get_by_role("button", name="立即检查").click()
            page.locator(".toast", has_text="没有新条目").wait_for(timeout=15000)
            page.locator(".card").first.get_by_role("button", name="删除").click()
            page.wait_for_selector(".card", state="detached", timeout=8000)
            assert "还没有订阅源" in page.locator(".empty-title").inner_text()
            page.locator(".nav-item", has_text="全部任务").click()

        def test_no_js_errors():
            assert not page_errors, f"页面异常：{page_errors}"
            serious = [item for item in console_errors if "Failed to load resource" not in item]
            assert not serious, f"控制台错误：{serious}"

        checks = [
            ("首页加载/SSE", test_home),
            ("界面创建任务", test_create),
            ("任务详情", test_detail),
            ("列表删除任务", test_row_remove),
            ("界面暂停/继续", test_pause_resume),
            ("设置保存", test_settings_save),
            ("更新面板/回退/安全退出判断", test_update_panel),
            ("订阅创建/检查/删除", test_subscriptions),
            ("前端无 JS 异常", test_no_js_errors),
        ]
        for name, fn in checks:
            try:
                check(name, fn)
            except Exception:
                shot("error-state.png")
                raise
        browser.close()

    clean_tasks(client)
    print(f"\n===== {len(passed)} passed, {len(failed)} failed =====")
    for item in failed:
        print(" -", item)
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
