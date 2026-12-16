"""URL policy helpers for automatic background requests."""
from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from urllib.parse import urlsplit

from .errors import DownloadError


_TUN_FAKE_IP_NETS = (
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("2001:2::/48"),
)
_LOCAL_SUFFIXES = ("localhost", ".localhost", ".local", ".internal")


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _is_allowed_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address, host: str) -> bool:
    if address.is_global:
        return True
    # Clash / Sing-box TUN Fake-IP 模式会把公网域名解析到 198.18.0.0/15 或 2001:2::/48
    if not _is_ip_literal(host) and any(address in net for net in _TUN_FAKE_IP_NETS):
        return True
    return False


async def validate_public_http_url(url: str) -> str:
    """Validate an automatic-fetch URL and reject loopback/private destinations."""
    try:
        parsed = urlsplit(url.strip())
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ValueError("只支持有效的 HTTP/HTTPS 地址")
        if parsed.username or parsed.password:
            raise ValueError("地址不能包含用户名或密码")
        # 自动化测试专用的本地夹具开关；默认不设置，生产行为保持只允许公网地址。
        if os.environ.get("FERRY_TEST_ALLOW_LOCAL_URLS") == "1":
            return url.strip()
        host = parsed.hostname.rstrip(".").encode("idna").decode("ascii").lower()
        if host == "localhost" or any(host.endswith(s) for s in _LOCAL_SUFFIXES[1:]):
            raise DownloadError("后台订阅和更新请求不能访问本机或内网地址")
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    except DownloadError:
        raise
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
        if not _is_allowed_address(address, host):
            raise DownloadError("后台订阅和更新请求不能访问本机或内网地址")
    return url.strip()

