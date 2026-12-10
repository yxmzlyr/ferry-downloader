"""蓝奏云浏览器下载：用系统 Edge 执行 JS 过反爬，把文件下载到本地。

为什么需要浏览器：蓝奏云下载节点在 acw_sc__v2 之后还有一道「验证并下载」人机关卡，
服务端校验浏览器指纹，纯 HTTP 重放必然被拒（SignError）。真实浏览器能执行挑战 JS、
携带完整会话，从而拿到文件。

这里只把「浏览器下载」当作蓝奏云的兜底路径：纯 Python 能解析出直链就走多线程引擎，
解析不了才落到这里。使用 Playwright 的 **async API**，与任务的 asyncio 事件循环天然兼容
（sync API 依赖 greenlet，会被 asyncio 线程模型卡死）。
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Callable

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

Progress = Callable[[int], None]
Cancel = Callable[[], bool]

_AVAILABLE: bool | None = None


async def available() -> bool:
    """Playwright + 系统 Edge 是否可用（结果缓存，避免反复拉起浏览器探测）。"""
    global _AVAILABLE
    if _AVAILABLE is not None:
        return _AVAILABLE
    try:
        from playwright.async_api import async_playwright
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel="msedge", headless=True)
            await browser.close()
        _AVAILABLE = True
    except Exception:
        _AVAILABLE = False
    return _AVAILABLE


async def download(
    url: str,
    target: Path,
    *,
    on_progress: Progress | None = None,
    is_cancelled: Cancel | None = None,
    timeout: int = 600,
) -> tuple[bool, str]:
    """用系统 Edge 下载蓝奏云文件页到 target。

    返回 (成功, 信息)：成功时信息为建议文件名，失败时为可读错误。
    """
    on_progress = on_progress or (lambda _n: None)
    is_cancelled = is_cancelled or (lambda: False)

    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return False, "浏览器下载组件（Playwright）不可用，请手动获取直链后粘贴到 Ferry"

    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                channel="msedge", headless=True,
                args=["--disable-blink-features=AutomationControlled"],
            )
            try:
                return await _run(browser, url, target, on_progress, is_cancelled, timeout)
            finally:
                await browser.close()
    except Exception as exc:  # 浏览器不可用 / Edge 缺失等，统一转成可读错误
        return False, f"浏览器下载失败：{type(exc).__name__}: {exc}"


async def _run(browser, url: str, target: Path, on_progress, is_cancelled, timeout: int) -> tuple[bool, str]:
    ctx = await browser.new_context(user_agent=UA, locale="zh-CN", accept_downloads=True)
    page = await ctx.new_page()
    await page.goto(url, wait_until="domcontentloaded", timeout=60000)

    # 等 fn iframe 里的下载链接生成（页面 ajax 执行后会出现 3 个 <a>）
    frame = None
    for _ in range(80):
        if is_cancelled():
            return False, "已取消"
        await asyncio.sleep(0.5)
        for f in page.frames:
            if "/fn" in f.url:
                frame = f
                break
        if frame:
            break
    if frame is None:
        return False, "未找到下载入口（链接可能已失效）"

    download_obj = None
    for sel in ("a:has-text('普通下载')", "a:has-text('备用下载')", "a.txt"):
        try:
            if await frame.locator(sel).count() > 0:
                async with page.expect_download(timeout=120000) as info:
                    await frame.locator(sel).first.click()
                download_obj = await info.value
                break
        except Exception:
            continue
    if download_obj is None:
        return False, "未能触发下载（可能需要登录或链接失效）"

    suggested = download_obj.suggested_filename or ""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)

    # 并发：save_as 等待下载完成 + 主协程轮询临时文件大小做进度。
    save_task = asyncio.create_task(_save(download_obj, target))
    last = 0
    deadline = time.time() + timeout
    while not save_task.done():
        if is_cancelled():
            try:
                await download_obj.cancel()
            except Exception:
                pass
            return False, "已取消"
        if time.time() > deadline:
            try:
                await download_obj.cancel()
            except Exception:
                pass
            return False, "下载超时"
        try:
            tmp_path = await download_obj.path()
            size = Path(tmp_path).stat().st_size if tmp_path and Path(tmp_path).exists() else 0
        except Exception:
            size = last
        if size > last:
            on_progress(size - last)
            last = size
        await asyncio.sleep(0.3)

    ok, err = await save_task
    if ok:
        if last == 0:  # 小文件没轮询到，补一次全量
            try:
                on_progress(target.stat().st_size)
            except Exception:
                pass
        return True, suggested
    return False, err


async def _save(download_obj, target: Path) -> tuple[bool, str]:
    try:
        await download_obj.save_as(str(target))
        return True, ""
    except Exception as exc:
        return False, str(exc)
