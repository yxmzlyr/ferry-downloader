"""统一的任务创建入口：识别链接类型（直链 / HLS / BT），再按类型探测与落库。"""
from __future__ import annotations

from pathlib import Path
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from ..store.repo import TaskRepo
from .douyin import is_douyin
from .errors import DownloadError
from .extractor import _FFMPEG, _is_youtube, try_extract
from .hls import fetch_playlist
from .probe import build_headers, is_direct_cn_host, probe_all, sanitize_filename
from .resolver import resolve_page
from . import lanzou  # noqa: F401  # 导入即把网盘解析器注册进 resolver
from . import quark  # noqa: F401  # 导入即把夸克网盘解析器注册进 resolver

MAGNET_PREFIX = "magnet:?"
HLS_SUFFIXES = (".m3u8", ".m3u")
TORRENT_SUFFIXES = (".torrent",)
_PROBE_CACHE_TTL = 120.0
_PROBE_CACHE: dict[tuple[str, tuple[tuple[str, str], ...], tuple[str, ...]], tuple[float, dict[str, Any]]] = {}


def detect_kind(url: str) -> str:
    lowered = url.lower()
    if lowered.startswith(MAGNET_PREFIX):
        return "torrent"
    try:
        path = urlparse(lowered).path
    except ValueError:  # 畸形 URL 交给探测层给出可读错误
        return "http"
    if path.endswith(HLS_SUFFIXES):
        return "hls"
    if path.endswith(TORRENT_SUFFIXES):
        return "torrent"
    return "http"


def magnet_display_name(url: str) -> str:
    try:
        query = parse_qs(urlparse(url).query)
    except ValueError:
        return ""
    for key in ("dn", "displayname"):
        if query.get(key):
            return unquote(query[key][0])[:120]
    return ""


def filename_from_url(url: str) -> str:
    try:
        name = Path(urlparse(url).path).name
    except ValueError:
        return "download"
    return unquote(name)[:120] or "download"


async def _probe_with_direct_bypass(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    mirrors: list[str],
    direct_client: httpx.AsyncClient | None = None,
):
    if is_direct_cn_host(url):
        if direct_client is not None:
            return await probe_all(direct_client, url, headers, mirrors)
        async with httpx.AsyncClient(
            follow_redirects=True,
            trust_env=False,
            timeout=httpx.Timeout(connect=20.0, read=60.0, write=30.0, pool=20.0),
        ) as dc:
            return await probe_all(dc, url, headers, mirrors)
    return await probe_all(client, url, headers, mirrors)


async def probe_link(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    mirrors: list[str] | None = None,
    cookies_browser: str | None = None,
    proxy: str | None = None,
    cookie_file: str | None = None,
    youtube_guest: bool = True,
    direct_client: httpx.AsyncClient | None = None,
    quark_cookie: str | None = None,
) -> dict[str, Any]:
    """给前端预览用的探测结果，字段在三种类型间保持同名同义。"""
    # 视频页面链接：借 yt-dlp 提取，让预览直接显示真实标题/格式
    user_agent = str(headers.get("User-Agent") or "")
    extracted = await try_extract(url, user_agent, cookies_browser, proxy, cookie_file, youtube_guest)
    if extracted.needs_ffmpeg:
        # 音视频分离源（如 B 站 / YouTube 高画质）：走 yt-dlp 完整下载 + ffmpeg 合并
        title = (extracted.title or "").strip()
        if extracted.is_youtube and extracted.used_guest:
            note = "YouTube 免登录模式 · 支持画质选择与多线程加速"
        elif extracted.is_youtube:
            note = "YouTube 视频下载 · 支持画质选择与多线程加速"
        else:
            note = "视频页下载（音视频合并）"
        return {
            "kind": "video",
            "filename": title or "video.mp4",
            "total": 0,
            "unit": "byte",
            "ranges": False,
            "content_type": "video/*",
            "etag": None,
            "last_modified": None,
            "suggested_connections": 8,
            "mirrors": [],
            "usable_mirrors": [],
            "thumbnail": extracted.thumbnail,
            "duration": round(extracted.duration, 1) if extracted.duration else 0,
            "uploader": extracted.uploader,
            "qualities": extracted.qualities,
            "is_youtube": extracted.is_youtube,
            "used_guest": extracted.used_guest,
            "note": note,
        }
    if not extracted.ok and extracted.error and (extracted.is_youtube or is_douyin(url)):
        prefix = "YouTube 解析失败" if extracted.is_youtube else "抖音解析失败"
        raise DownloadError(f"{prefix}：{extracted.error}")
    # 网盘 / 中转页解析（可插拔）；未命中或失败一律静默回退，不影响直链
    resolve_headers = dict(headers)
    if quark_cookie:
        resolve_headers["X-Quark-Cookie"] = quark_cookie
    resolved = await resolve_page(client, url, resolve_headers)
    resolved_name = ""
    resolved_note = ""
    if resolved is not None and not resolved.ok and resolved.error:
        raise DownloadError(resolved.error)
    if resolved is not None and resolved.ok:
        resolved_note = resolved.note or ""
        if resolved.kind == "browser":
            return {
                "kind": "browser",
                "filename": resolved.filename or "download",
                "total": 0,
                "unit": "byte",
                "ranges": False,
                "content_type": None,
                "etag": None,
                "last_modified": None,
                "suggested_connections": 0,
                "mirrors": [],
                "usable_mirrors": [],
                "note": resolved.note or "浏览器下载（需人机验证）",
            }
        url = resolved.url or url
        if resolved.headers:
            merged = dict(headers)
            merged.update(resolved.headers)
            headers = merged
        resolved_name = resolved.filename or resolved.title
    if extracted.ok:
        preview_url = extracted.url
        if extracted.headers:
            merged = dict(headers)
            merged.update(extracted.headers)
            headers = merged
        if preview_url.lower().endswith((".m3u8", ".m3u")) or extracted.kind == "hls":
            try:
                playlist = await fetch_playlist(client, preview_url, headers)
                return {
                    "kind": "hls",
                    "filename": extracted.filename or "video",
                    "total": len(playlist.segments),
                    "unit": "segment",
                    "ranges": False,
                    "content_type": "application/vnd.apple.mpegurl",
                    "etag": None,
                    "last_modified": None,
                    "suggested_connections": 8,
                    "duration": round(playlist.duration, 1),
                    "mirrors": [],
                    "usable_mirrors": [],
                    "note": f"来自视频页提取 · 共 {len(playlist.segments)} 片",
                }
            except DownloadError as exc:
                raise DownloadError(f"视频页提取的流解析失败：{exc}") from exc
        # 直链型：直接探测真实媒体地址（国内 CDN 自动直连绕过海外代理）
        result = await _probe_with_direct_bypass(client, preview_url, headers, [], direct_client)
        primary = result.primary
        return {
            "kind": "http",
            "filename": resolved_name or extracted.filename or primary.filename,
            "total": primary.total,
            "unit": "byte",
            "ranges": primary.ranges,
            "content_type": primary.content_type,
            "etag": primary.etag,
            "last_modified": primary.last_modified,
            "suggested_connections": primary.suggested_connections,
            "speed": primary.speed,
            "mirrors": [],
            "usable_mirrors": [],
            "thumbnail": extracted.thumbnail,
            "duration": round(extracted.duration, 1) if extracted.duration else 0,
            "uploader": extracted.uploader,
            "qualities": extracted.qualities,
            "is_youtube": extracted.is_youtube,
            "used_guest": extracted.used_guest,
            "note": "YouTube 免登录模式 · 支持画质选择" if (extracted.is_youtube and extracted.used_guest) else "来自视频页提取",
        }

    kind = detect_kind(url)
    if kind == "torrent":
        name = magnet_display_name(url) or filename_from_url(url).removesuffix(".torrent")
        return {
            "kind": "torrent",
            "filename": name,
            "total": 0,
            "unit": "byte",
            "ranges": False,
            "content_type": "application/x-bittorrent",
            "etag": None,
            "last_modified": None,
            "suggested_connections": 0,
            "mirrors": [],
            "usable_mirrors": [],
            "note": "磁力任务会在开始后连接 DHT 获取元数据",
        }

    if kind == "hls":
        try:
            playlist = await fetch_playlist(client, url, headers)
        except DownloadError:
            raise
        except Exception as exc:
            raise DownloadError(f"播放列表获取失败：{type(exc).__name__}: {exc}") from exc
        return {
            "kind": "hls",
            "filename": resolved_name or filename_from_url(url).rsplit(".", 1)[0] or "video",
            "total": len(playlist.segments),
            "unit": "segment",
            "ranges": False,
            "content_type": "application/vnd.apple.mpegurl",
            "etag": None,
            "last_modified": None,
            "suggested_connections": 8,
            "duration": round(playlist.duration, 1),
            "mirrors": [],
            "usable_mirrors": [],
            "note": f"分片式流媒体，共 {len(playlist.segments)} 片，约 {playlist.duration / 60:.0f} 分钟",
        }

    key = (url, tuple(sorted((k, str(v)) for k, v in headers.items())), tuple(mirrors or ()))
    now = time.monotonic()
    cached = _PROBE_CACHE.get(key)
    if cached and (now - cached[0]) < _PROBE_CACHE_TTL:
        return dict(cached[1])

    result = await _probe_with_direct_bypass(client, url, headers, mirrors or [], direct_client)
    primary = result.primary
    out = {
        "kind": "http",
        "filename": resolved_name or primary.filename,
        "total": primary.total,
        "unit": "byte",
        "ranges": primary.ranges,
        "content_type": primary.content_type,
        "etag": primary.etag,
        "last_modified": primary.last_modified,
        "suggested_connections": primary.suggested_connections,
        "speed": primary.speed,
        "mirrors": [item.as_dict() for item in result.mirrors],
        "usable_mirrors": [item.url for item in result.usable_mirrors],
    }
    if resolved_note:
        out["note"] = resolved_note
    if len(_PROBE_CACHE) >= 64:
        _PROBE_CACHE.clear()
    _PROBE_CACHE[key] = (now, out)
    return dict(out)


async def build_record(
    repo: TaskRepo,
    *,
    client: httpx.AsyncClient,
    url: str,
    mirrors: list[str] | None,
    directory: Path,
    filename: str | None,
    connections: int | None,
    headers: dict[str, str],
    checksum_type: str | None,
    checksum: str | None,
    start: bool,
    cookies_browser: str | None = None,
    proxy: str | None = None,
    cookie_file: str | None = None,
    youtube_guest: bool = True,
    quality: str | None = None,
    direct_client: httpx.AsyncClient | None = None,
    quark_cookie: str | None = None,
) -> dict[str, Any]:
    # 视频页面链接先借 yt-dlp 提取真实媒体地址；提取成功则复用现有 http/hls 引擎。
    # 提取失败/超时/非页面链接一律静默回退为普通直链，不影响原有能力。
    user_agent = str(headers.get("User-Agent") or "")
    extracted = await try_extract(url, user_agent, cookies_browser, proxy, cookie_file, youtube_guest)
    req_quality = (quality or "").strip().lower()
    force_video_task = bool(extracted.ok and req_quality and req_quality != "best")
    youtube_fallback = bool(_is_youtube(url) and _FFMPEG and not extracted.ok and not extracted.needs_ffmpeg)
    if extracted.needs_ffmpeg or force_video_task or youtube_fallback:
        # 音视频分离源（如 B 站 / YouTube 高画质），或用户指定了清晰度/仅音频：
        # 交给 yt-dlp 内部下载 + ffmpeg 合并，创建 video 任务。
        title = (extracted.title or "").strip()
        default_name = title or ("audio" if req_quality == "audio" else "video.mp4")
        chosen_name = (filename or "").strip() or default_name
        if req_quality == "audio" and chosen_name.lower().endswith(".mp4"):
            chosen_name = chosen_name[:-4]
        return repo.create({
            "url": url,
            "mirrors": [],
            "filename": sanitize_filename(chosen_name),
            "directory": str(directory),
            "total": 0,
            "connections": max(4, min(int(connections or 8), 16)),
            "headers": headers,
            "checksum_type": checksum_type,
            "checksum": checksum,
            "etag": None,
            "last_modified": None,
            "content_type": None,
            "ranges": 0,
            "kind": "video",
            "meta": {"quality": req_quality or "best"},
            "status": "queued" if start else "paused",
        })
    if extracted.ok:
        url = extracted.url
        if extracted.filename and not filename:
            filename = extracted.filename
        # 某些源要求携带特定请求头（Referer / Cookie），合并进现有 headers
        if extracted.headers:
            merged = dict(headers)
            merged.update(extracted.headers)
            headers = merged

    # 网盘 / 中转页解析（可插拔）；未命中静默回退。解析出的直链复用现有 http/hls 引擎。
    probe_headers = build_headers(user_agent, headers)
    if quark_cookie:
        probe_headers["X-Quark-Cookie"] = quark_cookie
    resolved = await resolve_page(client, url, probe_headers)
    if resolved is not None and not resolved.ok and resolved.error:
        raise DownloadError(resolved.error)
    if resolved is not None and resolved.ok:
        if resolved.kind == "browser":
            # 需要浏览器人机验证（如蓝奏云）：创建浏览器下载任务，保留原始页面 URL
            return repo.create({
                "url": resolved.url,
                "mirrors": [],
                "filename": sanitize_filename(
                    (filename or "").strip() or resolved.filename or "download"
                ),
                "directory": str(directory),
                "total": 0,
                "connections": 0,
                "headers": headers,
                "checksum_type": checksum_type,
                "checksum": checksum,
                "etag": None,
                "last_modified": None,
                "content_type": None,
                "ranges": 0,
                "kind": "browser",
                "status": "queued" if start else "paused",
            })
        url = resolved.url or url
        if resolved.filename and not filename:
            filename = resolved.filename
        if resolved.headers:
            merged = dict(headers)
            merged.update(resolved.headers)
            headers = merged

    kind = detect_kind(url)
    try:
        profile = await probe_link(client, url, headers, mirrors, direct_client=direct_client)
    except DownloadError:
        raise
    except Exception as exc:  # 网络层异常统一转成可读的下载错误
        raise DownloadError(f"解析失败：{type(exc).__name__}: {exc}") from exc

    record: dict[str, Any] = {
        "url": url,
        "mirrors": profile.get("usable_mirrors") or [],
        # 文件名可能来自用户输入 / 磁力 dn / 服务器头：一律净化，禁止路径穿越
        "filename": sanitize_filename(
            (filename or "").strip() or str(profile["filename"])
        ),
        "directory": str(directory),
        "total": profile["total"],
        "connections": min(int(connections or 8), 32),
        "headers": headers,
        "checksum_type": checksum_type,
        "checksum": checksum,
        "etag": profile.get("etag"),
        "last_modified": profile.get("last_modified"),
        "content_type": profile.get("content_type"),
        "ranges": profile.get("ranges", False),
        "kind": kind,
        "status": "queued" if start else "paused",
    }

    if kind == "hls":
        record["total"] = profile["total"]
        record["connections"] = max(1, min(int(connections or 8), 16))
    elif kind == "torrent":
        record["connections"] = 0
    elif not profile.get("ranges"):
        record["connections"] = 1

    if kind == "hls" and not Path(record["filename"]).suffix:
        record["filename"] += ".ts"
    if kind == "torrent" and not record["filename"]:
        raise DownloadError("无法识别种子名称")
    return repo.create(record)
