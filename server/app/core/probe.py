"""链接探测：体积、是否支持 Range、文件名、镜像可用性与大致速率。"""
from __future__ import annotations

import posixpath
import re
import time
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import unquote, urlparse

import httpx

from ..config import MIN_SEGMENT_SIZE
from .errors import DownloadError
from .resolver import looks_like_html

SAMPLE_BYTES = 128 * 1024
_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_CONTENT_RANGE = re.compile(r"bytes\s+\d+-\d+/(\d+|\*)")
_DIRECT_CN_HOSTS = (
    "douyin.com", "iesdouyin.com", "douyinvod.com", "douyinstatic.com",
    "bytedance.com", "bytevcloud.com", "zjcdn.com", "snssdk.com", "amemv.com",
    "bilibili.com", "b23.tv", "bilivideo.com", "bilivideo.cn", "hdslb.com", "acgvideo.com",
    "kuaishou.com", "kwimgs.com", "yximgs.com",
    "xiaohongshu.com", "xhslink.com", "xhscdn.com",
    "weibo.com", "weibocdn.com",
    "quark.cn", "uc.cn", "aliyuncs.com",
)


def is_direct_cn_host(url: str) -> bool:
    """国内主流视频平台与 CDN 域名直连，避免被系统海外代理节点拦截导致 ConnectError。"""
    try:
        host = urlparse(url).netloc.lower().split(":")[0]
    except ValueError:
        return False
    return any(host == h or host.endswith(f".{h}") for h in _DIRECT_CN_HOSTS)


@dataclass
class ProbeInfo:
    url: str
    total: int
    ranges: bool
    filename: str
    content_type: str | None = None
    etag: str | None = None
    last_modified: str | None = None
    speed: int = 0
    error: str | None = None
    ok: bool = True

    @property
    def suggested_connections(self) -> int:
        if not self.ranges or self.total <= 0:
            return 1
        return max(1, min(32, self.total // MIN_SEGMENT_SIZE))

    def as_dict(self) -> dict:
        return {
            "url": self.url,
            "ok": self.ok,
            "total": self.total,
            "ranges": self.ranges,
            "speed": self.speed,
            "error": self.error,
            "filename": self.filename,
        }


@dataclass
class ProbeSet:
    primary: ProbeInfo
    mirrors: list[ProbeInfo] = field(default_factory=list)

    @property
    def usable_mirrors(self) -> list[ProbeInfo]:
        """体积一致且支持 Range 的镜像才参与分段，避免拼出坏文件。"""
        if not self.primary.ranges:
            return []
        return [
            item for item in self.mirrors
            if item.ok and item.ranges and item.total == self.primary.total
            and item.url != self.primary.url
        ]

    def urls(self) -> list[str]:
        return [self.primary.url] + [item.url for item in self.usable_mirrors]


def sanitize_filename(name: str) -> str:
    name = unicodedata.normalize("NFC", unquote(name)).strip()
    name = _ILLEGAL.sub("_", name).strip(" .")
    if not name:
        name = "download"
    # Windows 设备名（CON、NUL、COM1…）不能作为文件名
    if name.split(".")[0].upper() in _RESERVED:
        name = f"_{name}"
    if len(name) > 120:
        stem, dot, suffix = name.rpartition(".")
        name = f"{stem[:110]}{dot}{suffix[:8]}" if dot and len(suffix) <= 8 else name[:120]
    return name


def filename_from_disposition(header: str | None) -> str | None:
    if not header:
        return None
    extended = re.search(r"filename\*\s*=\s*([^']*)''([^;]+)", header, re.IGNORECASE)
    if extended:
        return sanitize_filename(extended.group(2))
    simple = re.search(r'filename\s*=\s*"?([^";]+)"?', header, re.IGNORECASE)
    if simple:
        return sanitize_filename(simple.group(1))
    return None


def filename_from_url(url: str) -> str:
    try:
        path = urlparse(url).path
    except ValueError:  # 非法 IPv6 等畸形 URL
        return "download"
    base = posixpath.basename(path.rstrip("/"))
    if not base:
        return "download"
    return sanitize_filename(base)


def build_headers(user_agent: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {"User-Agent": user_agent, "Accept": "*/*", "Accept-Encoding": "identity"}
    for key, value in (extra or {}).items():
        if key and value:
            headers[key] = value
    return headers


async def probe_url(
    client: httpx.AsyncClient, url: str, headers: dict[str, str]
) -> ProbeInfo:
    request_headers = dict(headers)
    request_headers["Range"] = f"bytes=0-{SAMPLE_BYTES - 1}"
    started = time.perf_counter()
    received = 0
    sample = bytearray()
    try:
        async with client.stream("GET", url, headers=request_headers) as response:
            status = response.status_code
            content_type = response.headers.get("content-type") or ""
            # 重定向跟随后，真实地址才是最终要下载的；回写避免每次下载都重走跳转链
            final_url = str(response.url)
            if status == 416:
                total = _total_from_416(response.headers.get("content-range"))
                return ProbeInfo(
                    url=final_url, total=total, ranges=True, filename=filename_from_url(final_url),
                    etag=response.headers.get("etag"),
                    last_modified=response.headers.get("last-modified"),
                )
            if status >= 400:
                raise DownloadError(f"服务器返回 HTTP {status}")

            ranges = status == 206
            total = _total_from_headers(response.headers, ranges)
            async for chunk in response.aiter_bytes(8192):
                received += len(chunk)
                if len(sample) < 512:
                    sample += chunk[: 512 - len(sample)]
                if received >= SAMPLE_BYTES:
                    break

            # 网页误判防护：探测到 HTML 说明这是「网页/中转页」，不是可直接下载的文件。
            # 宁可明确报错，也不要把一个网页存成 .html 垃圾文件。
            if status == 200 and looks_like_html(content_type, bytes(sample)):
                return ProbeInfo(
                    url=final_url, total=0, ranges=False,
                    filename=filename_from_url(url), ok=False,
                    error="这是一个网页链接，不是可直接下载的文件；若为网盘分享，请解析后提供真实直链",
                )

            elapsed = max(time.perf_counter() - started, 1e-3)
            return ProbeInfo(
                url=final_url,
                total=total,
                ranges=ranges,
                filename=filename_from_disposition(response.headers.get("content-disposition"))
                or filename_from_url(final_url),
                content_type=content_type,
                etag=response.headers.get("etag") or response.headers.get("last-modified"),
                last_modified=response.headers.get("last-modified"),
                speed=int(received / elapsed),
            )
    except httpx.HTTPError as exc:
        return ProbeInfo(
            url=url, total=0, ranges=False, filename=filename_from_url(url),
            ok=False, error=f"{type(exc).__name__}: {exc}",
        )
    except DownloadError as exc:
        return ProbeInfo(
            url=url, total=0, ranges=False, filename=filename_from_url(url),
            ok=False, error=str(exc),
        )
    except Exception as exc:  # 非法 URL / 解码异常等
        return ProbeInfo(
            url=url, total=0, ranges=False, filename=filename_from_url(url),
            ok=False, error=f"{type(exc).__name__}: {exc}",
        )


async def head_signature(
    client: httpx.AsyncClient, url: str, headers: dict[str, str]
) -> str | None:
    """续传前校验源文件是否变化，避免把新旧两版数据拼在一起。"""
    try:
        response = await client.head(url, headers=headers)
        if response.status_code >= 400:
            return None
        return (
            response.headers.get("etag")
            or response.headers.get("last-modified")
            or response.headers.get("content-length")
        )
    except httpx.HTTPError:
        return None


async def probe_all(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], mirrors: list[str]
) -> ProbeSet:
    primary = await probe_url(client, url, headers)
    if not primary.ok:
        raise DownloadError(primary.error or "链接不可用")
    if not primary.total and not primary.ranges:
        # 无 Content-Length 也不支持 Range：仍可下载，只是无进度百分比
        primary.total = 0

    usable: list[ProbeInfo] = []
    for mirror in mirrors[:8]:
        if mirror == url:
            continue
        usable.append(await probe_url(client, mirror, headers))
    return ProbeSet(primary=primary, mirrors=usable)


def _total_from_headers(headers: httpx.Headers, ranges: bool) -> int:
    content_range = headers.get("content-range")
    if ranges and content_range:
        matched = _CONTENT_RANGE.search(content_range)
        if matched and matched.group(1) != "*":
            return int(matched.group(1))
    length = headers.get("content-length")
    if length and length.isdigit():
        return int(length)
    return 0


def _total_from_416(content_range: str | None) -> int:
    if not content_range:
        return 0
    matched = re.search(r"/(\d+)$", content_range)
    return int(matched.group(1)) if matched else 0
