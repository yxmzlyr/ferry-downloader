"""本机代理自动识别（供页面提取、夸克网盘等网络请求共用）。"""
from __future__ import annotations

import socket
import urllib.request
from urllib.parse import urlsplit


_LOCAL_PROXY_CANDIDATES: tuple[tuple[int, str], ...] = (
    (7897, "http"),
    (7890, "http"),
    (10809, "http"),
    (7891, "http"),
    (2080, "http"),
    (10808, "socks5"),
    (1080, "socks5"),
    (1081, "socks5"),
)


def normalize_proxy(value: str | None) -> str:
    """启动恢复和热切换使用相同的代理校验，不在异常中暴露凭据。"""
    raw = (value or "").strip()
    if not raw:
        return ""
    if not raw.lower().startswith(("http://", "https://", "socks5://", "socks5h://")):
        raise ValueError("代理地址需以 http://、https://、socks5:// 或 socks5h:// 开头")
    try:
        proxy = urlsplit(raw)
        if not proxy.hostname or any(c.isspace() for c in proxy.hostname) or proxy.port == 0:
            raise ValueError
    except ValueError:
        raise ValueError("代理主机或端口无效") from None
    return raw


def detect_local_proxy() -> dict[str, str | None]:
    """自动识别本机代理：优先读取 Windows 系统代理，其次探测常见本地代理端口。"""
    try:
        proxies = urllib.request.getproxies()
        sys_proxy = proxies.get("https") or proxies.get("http")
        if sys_proxy:
            return {"proxy": sys_proxy, "source": "system"}
    except Exception:
        pass
    for port, scheme in _LOCAL_PROXY_CANDIDATES:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.08):
                return {"proxy": f"{scheme}://127.0.0.1:{port}", "source": "local_port"}
        except OSError:
            continue
    return {"proxy": None, "source": "none"}


def effective_proxy(proxy: str | None = None) -> str | None:
    """用户显式填写的代理优先；留空时自动识别系统代理或本地代理端口。"""
    text = str(proxy or "").strip()
    if text:
        return text
    return detect_local_proxy().get("proxy")
