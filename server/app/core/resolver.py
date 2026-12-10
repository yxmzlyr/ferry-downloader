"""通用链接解析：把「用户输入的链接」解析成「真实下载地址」。

三类输入的分流顺序（由调用方编排）：
1. 视频页 → yt-dlp（extractor，已有）；
2. 网盘 / 中转页 → 本模块注册的解析器（可插拔）；
3. 普通直链 → 交给探测与分段引擎，兜底时识别「网页」给出可读提示。

设计原则：解析失败一律静默回退（返回 None 或 ok=False），绝不让解析器拖慢、
更不误伤普通直链。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

# --------------------------------------------------------------------- 结果与判定
@dataclass
class ResolvedLink:
    """网盘 / 中转页解析结果。ok=False 表示未解析出直链，调用方按原链接继续。"""
    ok: bool
    url: str = ""
    filename: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    kind: str = "http"      # http / hls / video / torrent
    title: str = ""
    note: str = ""
    error: str = ""


_HTML_PREFIX = (b"<!doctype html", b"<html", b"<head", b"<meta http-equiv")

_TOTAL_SNIPPET = re.compile(rb"<html[\s\S]{0,2000}")


def looks_like_html(content_type: str, sample: bytes) -> bool:
    """判断一个 200 响应是不是「网页」而非文件。sample 是响应开头的一小段。

    只有 content-type 明确为 html 且开头是 html 标记才判真，避免误伤
    用 text/html 兜底传文件的极少数源（宁可漏判也不能把真文件挡掉）。
    """
    if not sample or "html" not in (content_type or "").lower():
        return False
    head = sample[:512].lstrip().lower()
    return head.startswith(_HTML_PREFIX)


# --------------------------------------------------------------------- 解析器注册表
Resolver = Callable[[Any, str, dict[str, str]], Awaitable[ResolvedLink | None]]

_RESOLVERS: dict[str, Resolver] = {}


def register(*domains: str) -> Callable[[Resolver], Resolver]:
    """装饰器：把一个「(client, url, headers) -> ResolvedLink|None」注册为解析器。

    例：@register("lanzou.com", "lanzouw.com", "lanzoui.com")
    """
    def decorator(fn: Resolver) -> Resolver:
        for domain in domains:
            _RESOLVERS[domain.lower()] = fn
        return fn
    return decorator


def _match_host(host: str) -> Resolver | None:
    host = host.lower()
    if host in _RESOLVERS:
        return _RESOLVERS[host]
    for domain, fn in _RESOLVERS.items():
        if host.endswith("." + domain):
            return fn
    return None


async def resolve_page(client, url: str, headers: dict[str, str]) -> ResolvedLink | None:
    """按域名分发到注册的网盘解析器；未命中或解析失败返回 None（回退为普通链接）。"""
    try:
        host = urlparse(url).netloc
    except ValueError:
        return None
    fn = _match_host(host)
    if fn is None:
        return None
    try:
        return await fn(client, url, headers)
    except Exception:
        # 网盘解析是尽力而为，任何异常都不影响主流程
        return None


__all__ = ["ResolvedLink", "looks_like_html", "register", "resolve_page"]
