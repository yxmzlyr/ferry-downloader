"""URL policy helpers for automatic background requests."""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

from .errors import DownloadError


async def validate_public_http_url(url: str) -> str:
    """Validate an automatic-fetch URL and reject loopback/private destinations."""
    try:
        parsed = urlsplit(url.strip())
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ValueError("只支持有效的 HTTP/HTTPS 地址")
        if parsed.username or parsed.password:
            raise ValueError("地址不能包含用户名或密码")
        host = parsed.hostname.rstrip(".").encode("idna").decode("ascii")
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    except (ValueError, UnicodeError) as exc:
        raise DownloadError(f"地址无效：{exc}") from exc

    try:
        records = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM),
            timeout=3,
        )
    except (OSError, asyncio.TimeoutError) as exc:
        raise DownloadError("无法解析订阅/更新地址的主机名") from exc
    if not records:
        raise DownloadError("地址主机名没有可用 IP")
    for record in records:
        try:
            address = ipaddress.ip_address(record[4][0].split("%", 1)[0])
        except ValueError as exc:
            raise DownloadError("地址解析结果无效") from exc
        if not address.is_global:
            raise DownloadError("后台订阅和更新请求不能访问本机或内网地址")
    return url.strip()

