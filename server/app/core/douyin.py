"""抖音视频分享链接解析器：无需登录即可提取无水印 MP4 直链与元数据。

原理：
1. 短链（如 https://v.douyin.com/xxxx/）先通过移动 UA 跟随重定向拿到真实 video_id；
2. 用本机无头 Edge（直连国内网络，绕过系统代理）打开桌面视频页 https://www.douyin.com/video/{video_id}，
   监听 `aweme/v1/web/aweme/detail` 接口响应即可拿到完整 `aweme_detail` JSON（标题/作者/封面/高清直链）。
"""
from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import urlparse

import httpx

_DOUYIN_HOSTS = ("douyin.com", "iesdouyin.com", "v.douyin.com")
_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Mobile/15E148 Safari/604.1"
)
_DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_VIDEO_ID_RE = re.compile(r"(?:/video/|/note/|modal_id=)(\d{15,22})")


def is_douyin(url: str) -> bool:
    try:
        host = urlparse(url).netloc.lower().split(":")[0]
    except ValueError:
        return False
    return any(host == h or host.endswith(f".{h}") for h in _DOUYIN_HOSTS)


async def _resolve_video_id(url: str) -> str | None:
    m = _VIDEO_ID_RE.search(url)
    if m:
        return m.group(1)
    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            trust_env=False,
            timeout=12.0,
            headers={"User-Agent": _MOBILE_UA},
        ) as client:
            resp = await client.get(url)
            final_url = str(resp.url)
            m2 = _VIDEO_ID_RE.search(final_url)
            if m2:
                return m2.group(1)
            m3 = _VIDEO_ID_RE.search(resp.text[:8192])
            if m3:
                return m3.group(1)
    except Exception:
        return None
    return None


def _pick_best_video_url(video: dict[str, Any]) -> str:
    candidates: list[tuple[int, str]] = []
    for item in video.get("bit_rate") or []:
        if not isinstance(item, dict):
            continue
        br = int(item.get("bit_rate") or 0)
        urls = (item.get("play_addr") or {}).get("url_list") or []
        for u in urls:
            if isinstance(u, str) and u.startswith("http"):
                candidates.append((br, u))
    if candidates:
        candidates.sort(key=lambda pair: (pair[0], "douyinvod.com" in pair[1]), reverse=True)
        return candidates[0][1].replace("playwm", "play")

    play_urls = (video.get("play_addr") or {}).get("url_list") or []
    for u in play_urls:
        if isinstance(u, str) and u.startswith("http"):
            return u.replace("playwm", "play")
    return ""


async def extract_douyin(url: str) -> dict[str, Any]:
    """解析抖音视频分享链接，返回直链与封面/作者/时长等元数据。"""
    video_id = await _resolve_video_id(url)
    if not video_id:
        return {"ok": False, "error": "无法从抖音链接中识别视频 ID"}

    try:
        from playwright.async_api import async_playwright
    except Exception:
        return {"ok": False, "error": "缺少 Playwright 组件，无法解析抖音页面"}

    detail_payload: dict[str, Any] = {}
    got_detail = asyncio.Event()

    async with async_playwright() as pw:
        browser = None
        for channel in ("msedge", "chrome", None):
            try:
                kwargs: dict[str, Any] = {
                    "headless": True,
                    "args": ["--no-proxy-server", "--disable-blink-features=AutomationControlled"],
                }
                if channel:
                    kwargs["channel"] = channel
                browser = await pw.chromium.launch(**kwargs)
                break
            except Exception:
                continue
        if browser is None:
            return {"ok": False, "error": "未找到可用的 Edge/Chrome 浏览器来解析抖音页面"}

        try:
            ctx = await browser.new_context(
                viewport={"width": 1280, "height": 800},
                locale="zh-CN",
                user_agent=_DESKTOP_UA,
            )
            page = await ctx.new_page()

            async def _on_response(resp: Any) -> None:
                if got_detail.is_set():
                    return
                if "aweme/v1/web/aweme/detail" not in resp.url or resp.status != 200:
                    return
                try:
                    data = await resp.json()
                    aw = data.get("aweme_detail")
                    if isinstance(aw, dict) and aw.get("video"):
                        detail_payload["aweme"] = aw
                        got_detail.set()
                except Exception:
                    pass

            page.on("response", _on_response)
            target_url = f"https://www.douyin.com/video/{video_id}"
            try:
                await page.goto(target_url, wait_until="domcontentloaded", timeout=18000)
                await asyncio.wait_for(got_detail.wait(), timeout=14.0)
            except asyncio.TimeoutError:
                pass
        finally:
            await browser.close()

    aw = detail_payload.get("aweme")
    if not aw:
        return {"ok": False, "error": "抖音页面未返回视频详情，可能视频已删除或需要验证"}

    video = aw.get("video") or {}
    direct_url = _pick_best_video_url(video)
    if not direct_url:
        return {"ok": False, "error": "未提取到抖音视频播放地址"}

    raw_desc = str(aw.get("desc") or "").strip()
    first_line = next((line.strip() for line in raw_desc.splitlines() if line.strip()), "")
    title = (first_line[:80] if first_line else "") or f"douyin_{video_id}"
    uploader = str((aw.get("author") or {}).get("nickname") or "").strip()
    duration = float(video.get("duration") or 0) / 1000.0
    cover_urls = (video.get("cover") or {}).get("url_list") or []
    thumbnail = str(cover_urls[0]) if cover_urls else ""

    return {
        "ok": True,
        "url": direct_url,
        "filename": f"{title}.mp4",
        "headers": {"Referer": "https://www.douyin.com/", "User-Agent": _DESKTOP_UA},
        "title": title,
        "thumbnail": thumbnail,
        "duration": duration,
        "uploader": uploader,
    }
