"""单切片下载：Range 续传、多源轮换、失败退避。

每个切片写自己的 .part 文件，天然支持断点续传；最终合并成完整文件。
"""
from __future__ import annotations

import asyncio
import contextlib
import errno
from pathlib import Path
from typing import Callable

import httpx

from .errors import DownloadError, RangeUnsupported, Stopped
from .segment import Segment, parse_content_range
from .throttle import ChainLimiter

CHUNK = 64 * 1024


async def fetch_segment(
    *,
    client: httpx.AsyncClient,
    segment: Segment,
    part_path: Path,
    urls: list[str],
    headers: dict[str, str],
    limiter: ChainLimiter,
    stop: asyncio.Event,
    on_gain: Callable[[int], None],
    max_rounds: int = 3,
    total: int = 0,
) -> None:
    part_path.parent.mkdir(parents=True, exist_ok=True)
    expected = segment.expected if segment.end is not None else total or None
    failures = 0
    total_attempts = max(1, len(urls) * max_rounds)
    while True:
        if stop.is_set():
            raise Stopped
        url = urls[failures % len(urls)]
        try:
            # 中途断线时之前的请求可能已写入部分字节，每次重试都以磁盘为准。
            done = _part_size(part_path)
            if expected is not None and done > expected:
                part_path.unlink()
                done = 0
            if done == expected:
                return
            await _stream_once(
                client=client, segment=segment, part_path=part_path, url=url,
                headers=headers, limiter=limiter, stop=stop, on_gain=on_gain, done=done, total=total,
            )
            return
        except (Stopped, RangeUnsupported):
            raise
        except (httpx.HTTPError, DownloadError, OSError) as exc:
            if isinstance(exc, OSError):
                if exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)):
                    raise DownloadError("切片存储空间不足，请释放空间后继续下载") from exc
                if exc.errno == errno.EROFS:
                    raise DownloadError("切片目录所在磁盘只读，请检查写入权限") from exc
            failures += 1
            if failures >= total_attempts:
                raise DownloadError(_describe(exc, failures)) from exc
            await asyncio.sleep(min(0.6 * (2 ** (failures - 1)), 8))


async def _stream_once(
    *,
    client: httpx.AsyncClient,
    segment: Segment,
    part_path: Path,
    url: str,
    headers: dict[str, str],
    limiter: ChainLimiter,
    stop: asyncio.Event,
    on_gain: Callable[[int], None],
    done: int,
    total: int,
) -> None:
    expected = segment.expected if segment.end is not None else total or None
    request_headers = {k: v for k, v in headers.items() if k.lower() != "range"}
    offset = segment.start + done
    if segment.end is not None:
        request_headers["Range"] = f"bytes={offset}-{segment.end}"
    elif offset:
        request_headers["Range"] = f"bytes={offset}-"

    async with client.stream("GET", url, headers=request_headers) as response:
        if response.status_code == 200:
            if segment.start != 0 or segment.end is not None:
                raise RangeUnsupported()
            if done:
                part_path.unlink(missing_ok=True)
                on_gain(-done)
                done = 0
            response_limit = expected
        elif response.status_code == 206:
            end, reported = parse_content_range(response.headers.get("content-range", ""), offset)
            if total and reported is not None and reported != total:
                raise DownloadError("源文件大小已变化，请重新探测")
            if expected is None:
                expected = reported
            response_limit = end - segment.start + 1
            if expected is None or response_limit > expected:
                raise DownloadError("服务器返回了无法确认完整性的分段范围")
        else:
            raise DownloadError(f"服务器返回 HTTP {response.status_code}")

        written = done
        with open(part_path, "ab", buffering=0) as handle:
            async for chunk in response.aiter_bytes(CHUNK):
                if stop.is_set():
                    raise Stopped
                if response_limit is not None and written + len(chunk) > response_limit:
                    raise DownloadError("服务器返回的数据超出请求范围")
                size = handle.write(chunk)
                written += size
                on_gain(size)
                if size != len(chunk):
                    raise DownloadError("切片未能完整写入磁盘")
                await limiter.consume(len(chunk))

    if expected is not None and written < expected:
        raise DownloadError(f"切片 {segment.index} 提前结束（{written}/{expected} 字节）")


def _part_size(path: Path) -> int:
    with contextlib.suppress(FileNotFoundError):
        return path.stat().st_size
    return 0


def _describe(exc: Exception, failures: int) -> str:
    if isinstance(exc, DownloadError):
        return str(exc)
    if isinstance(exc, OSError):
        return f"切片读写失败，请检查磁盘和文件权限（{type(exc).__name__}）"
    return f"网络中断，已重试 {failures} 次（{type(exc).__name__}）"


async def copy_into(source: Path, sink, hasher, on_progress: Callable[[int], None]) -> None:
    """把切片顺序写入最终文件，同时计算校验值。"""
    buffer = bytearray(1024 * 1024)
    view = memoryview(buffer)
    with open(source, "rb") as handle:
        while True:
            size = handle.readinto(buffer)
            if not size:
                break
            block = view[:size]
            sink.write(block)
            if hasher is not None:
                hasher.update(block)
            on_progress(size)
            await asyncio.sleep(0)


__all__ = ["fetch_segment", "copy_into", "CHUNK"]
