"""RSS / Atom 解析：只取「有哪些新条目」和「下载地址」。"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import httpx
from urllib.parse import urljoin

from .errors import DownloadError
from .url_policy import validate_public_http_url

MAX_FEED_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 5


@dataclass
class FeedItem:
    uid: str
    title: str
    link: str = ""
    download_url: str = ""
    published: str = ""
    size: int = 0
    tags: list[str] = field(default_factory=list)

    @property
    def target(self) -> str:
        return self.download_url or self.link


def _tag(element: ET.Element) -> str:
    return element.tag.split("}")[-1].lower()


def _text(element: ET.Element | None) -> str:
    return (element.text or "").strip() if element is not None else ""


def parse_feed(text: str) -> list[FeedItem]:
    try:
        root = ET.fromstring(text.strip())
    except ET.ParseError as exc:
        raise DownloadError(f"订阅内容不是合法的 XML：{exc}") from exc

    items: list[FeedItem] = []
    for node in root.iter():
        if _tag(node) not in ("item", "entry"):
            continue
        title = link = guid = published = enclosure = size = ""
        for child in node:
            name = _tag(child)
            if name == "title":
                title = _text(child)
            elif name == "link":
                href = child.get("href")
                link = href or _text(child) or link
                if child.get("rel") == "enclosure" and not enclosure:
                    enclosure = href or ""
                    # Atom 用 <link rel="enclosure" length="..."> 表达体积，
                    # 之前这里漏了 length，导致订阅条目 size 恒为 0。
                    length = child.get("length") or ""
                    size = int(length) if length.isdigit() else size
            elif name in ("guid", "id"):
                guid = _text(child) or guid
            elif name == "pubdate" or name == "updated" or name == "published":
                published = _text(child) or published
            elif name == "enclosure":
                enclosure = child.get("url") or enclosure
                length = child.get("length") or ""
                size = int(length) if length.isdigit() else 0
            elif name == "content" and child.get("url"):
                enclosure = enclosure or child.get("url")
        if not (link or enclosure):
            continue
        items.append(
            FeedItem(
                uid=guid or link or enclosure,
                title=title or link or enclosure,
                link=link,
                download_url=enclosure,
                published=published,
                size=size,
            )
        )
    return items


def match_keywords(title: str, keywords: str) -> bool:
    words = [word.strip().lower() for word in keywords.replace("，", ",").split(",") if word.strip()]
    if not words:
        return True
    haystack = title.lower()
    return any(word in haystack for word in words)


async def fetch_feed(
    client: httpx.AsyncClient, url: str, headers: dict[str, str] | None = None
) -> list[FeedItem]:
    current = await validate_public_http_url(url)
    for hop in range(MAX_REDIRECTS + 1):
        await validate_public_http_url(current)
        async with client.stream(
            "GET", current, headers=headers or {}, follow_redirects=False
        ) as response:
            if response.is_redirect:
                location = response.headers.get("location")
                if not location or hop >= MAX_REDIRECTS:
                    raise DownloadError("订阅重定向次数过多或缺少目标地址")
                current = urljoin(current, location)
                continue
            if response.status_code >= 400:
                raise DownloadError(f"订阅返回 HTTP {response.status_code}")
            length = response.headers.get("content-length")
            if length and length.isdigit() and int(length) > MAX_FEED_BYTES:
                raise DownloadError("订阅内容超过 2 MB 限制")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_FEED_BYTES:
                    raise DownloadError("订阅内容超过 2 MB 限制")
            encoding = response.encoding or "utf-8"
            try:
                return parse_feed(body.decode(encoding))
            except (LookupError, UnicodeDecodeError):
                return parse_feed(body.decode("utf-8-sig", errors="replace"))
    raise DownloadError("订阅重定向次数过多")
