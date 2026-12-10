"""HLS(m3u8) 协议解析：主/媒体播放列表、AES-128 密钥、分段地址。"""
from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urljoin

import httpx

from .errors import DownloadError


def _ciphers():
    """延迟加载 cryptography。

    它是带原生扩展的包（_rust.pyd），安全软件误杀或更新中断都可能让这个文件
    消失。放在模块顶层会连累整个后端起不来——只有真的遇到加密流才需要它，
    所以这里按需导入：缺了只影响 AES 加密的 HLS，其余下载照常。
    """
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:  # pragma: no cover - 取决于运行环境
        raise DownloadError(
            "缺少解密组件（cryptography），无法处理加密的 HLS 流。"
            "请重新安装 Ferry，或把安装目录加入安全软件白名单后重试。"
        ) from exc
    return Cipher, algorithms, modes


@dataclass
class Variant:
    uri: str
    bandwidth: int = 0
    resolution: str = ""


@dataclass
class HlsSegment:
    index: int
    uri: str
    duration: float = 0.0
    sequence: int = 0
    key_uri: str = ""
    iv: str = ""


@dataclass
class Playlist:
    url: str
    segments: list[HlsSegment] = field(default_factory=list)
    variants: list[Variant] = field(default_factory=list)
    init_uri: str = ""
    is_master: bool = False
    duration: float = 0.0


def parse_playlist(text: str, base_url: str) -> Playlist:
    playlist = Playlist(url=base_url)
    lines = [line.strip() for line in text.splitlines()]
    sequence = 0
    key_uri = ""
    iv = ""
    duration = 0.0
    pending_variant: Variant | None = None
    pending_inf: float | None = None

    for line in lines:
        if not line:
            continue
        if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            sequence = _int(line.split(":", 1)[1], 0)
            continue
        if line.startswith("#EXT-X-STREAM-INF:"):
            attrs = _attrs(line.split(":", 1)[1])
            pending_variant = Variant(
                uri="",
                bandwidth=_int(attrs.get("BANDWIDTH", "0"), 0),
                resolution=attrs.get("RESOLUTION", ""),
            )
            continue
        if line.startswith("#EXT-X-KEY:"):
            attrs = _attrs(line.split(":", 1)[1])
            if attrs.get("METHOD", "NONE") == "NONE":
                key_uri, iv = "", ""
            else:
                key_uri = urljoin(base_url, attrs.get("URI", ""))
                iv = attrs.get("IV", "")
            continue
        if line.startswith("#EXT-X-MAP:"):
            attrs = _attrs(line.split(":", 1)[1])
            if attrs.get("URI"):
                playlist.init_uri = urljoin(base_url, attrs["URI"])
            continue
        if line.startswith("#EXTINF:"):
            pending_inf = _float(line.split(":", 1)[1].split(",")[0], 0.0)
            continue
        if line.startswith("#"):
            continue

        target = urljoin(base_url, line)
        if pending_variant is not None:
            pending_variant.uri = target
            playlist.variants.append(pending_variant)
            pending_variant = None
            continue

        playlist.segments.append(
            HlsSegment(
                index=len(playlist.segments),
                uri=target,
                duration=pending_inf or duration or 0.0,
                sequence=sequence + len(playlist.segments),
                key_uri=key_uri,
                iv=iv,
            )
        )
        playlist.duration += pending_inf or 0.0
        pending_inf = None

    playlist.is_master = bool(playlist.variants) and not playlist.segments
    return playlist


def pick_variant(playlist: Playlist) -> Variant | None:
    if not playlist.variants:
        return None

    def resolution_rank(item: Variant) -> int:
        """RESOLUTION 形如 1920x1080；解析失败返回 0。用作 BANDWIDTH 缺失时的兜底。"""
        text = (item.resolution or "").lower().split("x", 1)
        try:
            width = int(text[0])
            height = int(text[1]) if len(text) > 1 else 0
        except (ValueError, IndexError):
            return 0
        # 用像素总数近似清晰度，避免单纯比宽高方向
        return width * height

    # 有的源只给 RESOLUTION 不给 BANDWIDTH（此时 bandwidth 全为 0），
    # max(bandwidth) 会静默选中第一个（最低清晰度）——用户想看 1080p 却拿到 720p。
    # 优先比带宽，带宽全为 0 时退化为比分辨率，再退化为第一个。
    best = max(
        playlist.variants,
        key=lambda item: (item.bandwidth, resolution_rank(item)),
    )
    return best


async def fetch_playlist(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], depth: int = 0
) -> Playlist:
    if depth > 2:
        raise DownloadError("播放列表嵌套层级过深")
    response = await client.get(url, headers=headers)
    if response.status_code >= 400:
        raise DownloadError(f"播放列表返回 HTTP {response.status_code}")
    playlist = parse_playlist(response.text, str(response.url))
    if playlist.is_master:
        variant = pick_variant(playlist)
        if not variant:
            raise DownloadError("主播放列表里没有可用的清晰度")
        return await fetch_playlist(client, variant.uri, headers, depth + 1)
    if not playlist.segments:
        raise DownloadError("播放列表里没有分片，可能是不支持的直播源")
    return playlist


async def fetch_bytes(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], limit: int = 64 * 1024 * 1024
) -> bytes:
    response = await client.get(url, headers=headers)
    if response.status_code >= 400:
        raise DownloadError(f"分片返回 HTTP {response.status_code}")
    data = response.content
    if len(data) > limit:
        raise DownloadError("分片体积异常")
    return data


def decrypt(data: bytes, key: bytes, iv_hex: str, sequence: int) -> bytes:
    if len(key) not in (16, 24, 32):
        raise DownloadError("AES 密钥长度不合法")
    Cipher, algorithms, modes = _ciphers()
    iv = _iv_bytes(iv_hex, sequence)
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    plain = decryptor.update(data) + decryptor.finalize()
    pad = plain[-1] if plain else 0
    if 1 <= pad <= 16 and plain.endswith(bytes([pad]) * pad):
        plain = plain[:-pad]
    return plain


def _iv_bytes(iv_hex: str, sequence: int) -> bytes:
    if iv_hex:
        cleaned = iv_hex.lower().removeprefix("0x")
        return bytes.fromhex(cleaned.zfill(32))[-16:]
    return int(sequence).to_bytes(16, "big")


def _attrs(text: str) -> dict[str, str]:
    """解析 HLS 属性列表，返回大写 key -> 去引号 value 的映射。

    属性值可用双引号包裹，引号内允许出现逗号（如 CODECS="avc1,mp4a"、
    URI="https://...?a,b"），因此不能简单按逗号 split——需要感知引号状态，
    只把「引号外的逗号」当分隔符。
    """
    result: dict[str, str] = {}
    pairs: list[str] = []
    buf: list[str] = []
    in_quotes = False
    for ch in text:
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
        elif ch == "," and not in_quotes:
            pairs.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if buf:
        pairs.append("".join(buf))

    for chunk in pairs:
        if "=" not in chunk:
            continue
        key, value = chunk.split("=", 1)
        result[key.strip().upper()] = value.strip().strip('"')
    return result


def _int(value: str, default: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _float(value: str, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default
