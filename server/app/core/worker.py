"""单切片下载：Range 续传、多源轮换、失败退避。

每个切片写自己的 .part 文件，天然支持断点续传；最终合并成完整文件。
"""
from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Callable

import httpx

from .errors import DownloadError, RangeUnsupported, Stopped
from .segment import Segment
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
) -> None:
    part_path.parent.mkdir(parents=True, exist_ok=True)
    expected = segment.expected
    done = _part_size(part_path)

    if expected is not None and done > expected:
        part_path.unlink(missing_ok=True)
        done = 0
    if expected is not None and done == expected:
        return

    failures = 0
    total_attempts = max(1, len(urls) * max_rounds)
    while True:
        if stop.is_set():
            raise Stopped
        url = urls[failures % len(urls)]
        try:
            done = await _stream_once(
                client=client, segment=segment, part_path=part_path, url=url,
                headers=headers, limiter=limiter, stop=stop, on_gain=on_gain, done=done,
            )
            return
        except (Stopped, RangeUnsupported):
            raise
        except (httpx.HTTPError, DownloadError, OSError) as exc:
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
) -> int:
    expected = segment.expected
    request_headers = dict(headers)
    offset = segment.start + done
    request_headers["Range"] = (
        f"bytes={offset}-" if segment.end is None else f"bytes={offset}-{segment.end}"
    )

    async with client.stream("GET", url, headers=request_headers) as response:
        if response.status_code == 200:
            if segment.start != 0 or segment.end is not None:
                raise RangeUnsupported()
            if done:
                part_path.unlink(missing_ok=True)
                done = 0
        elif response.status_code != 206:
            raise DownloadError(f"服务器返回 HTTP {response.status_code}")

        written = done
        with open(part_path, "ab", buffering=0) as handle:
            async for chunk in response.aiter_bytes(CHUNK):
                if stop.is_set():
                    raise Stopped
                if expected is not None and written + len(chunk) > expected:
                    chunk = chunk[: expected - written]
                if not chunk:
                    break
                handle.write(chunk)
                written += len(chunk)
                on_gain(len(chunk))
                await limiter.consume(len(chunk))

    if expected is not None and written < expected:
        raise DownloadError(f"切片 {segment.index} 提前结束（{written}/{expected} 字节）")
    return written


def _part_size(path: Path) -> int:
    with contextlib.suppress(OSError):
        return path.stat().st_size
    return 0


def _describe(exc: Exception, failures: int) -> str:
    if isinstance(exc, DownloadError):
        return str(exc)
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
