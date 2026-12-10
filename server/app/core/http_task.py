"""HTTP / HTTPS 直链任务：分段规划、连接池下载、合并、校验。"""
from __future__ import annotations

import asyncio
import hashlib
import os
from functools import partial
from pathlib import Path
from typing import Any

from . import manifest as mf
from .base_task import BaseTask
from .errors import DownloadError, RangeUnsupported, Stopped
from .fsutil import remove_dir
from .probe import ProbeInfo, build_headers, head_signature
from .segment import Segment, plan_segments, single_stream
from .task_utils import open_when_done
from .worker import copy_into, fetch_segment


class HttpTask(BaseTask):
    kind = "http"

    def __init__(self, record: dict[str, Any], **kwargs: Any) -> None:
        super().__init__(record, **kwargs)
        self.ranges: bool = bool(record.get("ranges", 1))
        self.etag: str | None = record.get("etag")
        self._manifest: mf.Manifest | None = None
        self._seg_done: list[int] = []
        if self.status == "done":
            candidate = self.directory / self.filename
            if candidate.exists():
                self.final_path = candidate

    # ---------------------------------------------------------------- 快照
    def segment_payload(self) -> list[dict[str, Any]]:
        if not self._manifest:
            return []
        done_map = self._seg_done if len(self._seg_done) == len(self._manifest.segments) else []
        return [
            {
                "index": index,
                "start": segment.start,
                "end": segment.end,
                "done": done_map[index] if index < len(done_map) else 0,
                "size": segment.expected or 0,
            }
            for index, segment in enumerate(self._manifest.segments)
        ]

    def meta_payload(self) -> dict[str, Any]:
        return {"ranges": self.ranges, "etag": self.etag}

    # ---------------------------------------------------------------- 主流程
    async def _run(self) -> None:
        try:
            self.status = "probing"
            await self._ensure_manifest()
            self.status = "downloading"
            self._persist(status="downloading")
            try:
                await self._download_segments()
            except RangeUnsupported:
                await self._fallback_single_stream()
            if self.stop.is_set():
                self.status = "paused"
                self._persist(status="paused", downloaded=self._downloaded)
                return
            self.status = "merging"
            self._persist(status="merging", downloaded=self._downloaded)
            await self._merge()
        except Stopped:
            self.status = "paused"
            self._persist(status="paused", downloaded=self._downloaded)
        except asyncio.CancelledError:
            self.status = "paused"
            raise
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__
            self.status = "error"
            self._persist(status="error", error=self.error, downloaded=self._downloaded)

    async def _ensure_manifest(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        existing = mf.load_manifest(self.workspace)

        if existing and existing.total == self.total and existing.segments:
            if await self._source_changed(existing):
                existing = None
            else:
                self._manifest = existing
                self._sync_segment_progress()
                return

        if self.total <= 0:
            info = await self._probe_now()
            self.total = info.total

        mf.reset_workspace(self.workspace)
        segments = plan_segments(self.total, self.connections) if self.ranges else single_stream()
        self._manifest = mf.Manifest(self.total, self.etag, segments)
        mf.save_manifest(self.workspace, self._manifest)
        self._sync_segment_progress()

    async def _source_changed(self, existing: mf.Manifest) -> bool:
        if not existing.etag:
            return False
        signature = await head_signature(self._client, self.url, self._headers())
        return bool(signature and signature != existing.etag)

    async def _probe_now(self) -> ProbeInfo:
        from .probe import probe_url

        info = await probe_url(self._client, self.url, self._headers())
        if not info.ok:
            raise DownloadError(info.error or "无法解析链接")
        self.etag = self.etag or info.etag
        return info

    async def _fallback_single_stream(self) -> None:
        """服务器对 Range 请求回了整包：退回单连接，避免拼出损坏文件。"""
        self.connections = 1
        self.ranges = False
        self._persist(connections=1)
        mf.reset_workspace(self.workspace)
        self._manifest = mf.Manifest(self.total, self.etag, single_stream())
        mf.save_manifest(self.workspace, self._manifest)
        self._sync_segment_progress()
        self.stop.clear()
        await self._download_segments()

    async def _download_segments(self) -> None:
        assert self._manifest is not None
        pending: asyncio.Queue[int] = asyncio.Queue()
        for segment in self._manifest.segments:
            if not self._segment_complete(segment):
                pending.put_nowait(segment.index)
        if pending.empty():
            return

        urls = [self.url] + [mirror for mirror in self.mirrors if mirror != self.url]
        workers = max(1, min(self.connections, pending.qsize()))
        results = await asyncio.gather(
            *(self._worker(pending, urls) for _ in range(workers)), return_exceptions=True
        )
        for result in results:
            if isinstance(result, RangeUnsupported):
                raise result
            if isinstance(result, BaseException) and not isinstance(result, Stopped):
                raise result

    async def _worker(self, pending: asyncio.Queue, urls: list[str]) -> None:
        assert self._manifest is not None
        while True:
            try:
                index = pending.get_nowait()
            except asyncio.QueueEmpty:
                return
            segment = self._manifest.segments[index]
            try:
                await fetch_segment(
                    client=self._client,
                    segment=segment,
                    part_path=self.workspace / segment.part_name,
                    urls=urls,
                    headers=self._headers(),
                    limiter=self.limiter,
                    stop=self.stop,
                    on_gain=partial(self._gain, index),
                )
            except BaseException:
                # 任一切片失败即让其余连接尽快收手，避免后台空转
                self.stop.set()
                raise

    def _gain(self, index: int, amount: int) -> None:
        self._downloaded += amount
        if index < len(self._seg_done):
            self._seg_done[index] += amount

    # ---------------------------------------------------------------- 合并与校验
    async def _merge(self) -> None:
        assert self._manifest is not None
        target = mf.unique_path(self.directory, self.filename)
        temp = target.with_name(target.name + ".part")
        hasher = _hasher(self.checksum_type)
        merged = 0

        def progress(size: int) -> None:
            nonlocal merged
            merged += size
            self._downloaded = merged

        with open(temp, "wb") as sink:
            for segment in self._manifest.segments:
                part = self.workspace / segment.part_name
                if not part.exists():
                    if segment.expected == 0:
                        continue
                    raise DownloadError(f"缺少切片 {segment.part_name}，请重新下载")
                if segment.expected is not None and part.stat().st_size != segment.expected:
                    raise DownloadError(
                        f"切片 {segment.part_name} 大小异常"
                        f"（{part.stat().st_size}/{segment.expected} 字节），请重新下载"
                    )
                await copy_into(part, sink, hasher, progress)

        if merged != self.total:
            if all(segment.expected is not None for segment in self._manifest.segments):
                # 分段任务每片长度已知，总长不符只可能是数据不完整，不能当成成功
                raise DownloadError(
                    f"合并后大小与预期不一致（{merged}/{self.total} 字节），请重新下载"
                )
            # 单流任务可能没有 Content-Length，以实际合并结果为准
            self.total = merged
        if hasher is not None and self.checksum and hasher.hexdigest().lower() != self.checksum.lower():
            bad = target.with_suffix(target.suffix + ".corrupt")
            os.replace(temp, bad)
            raise DownloadError(f"校验不通过（{self.checksum_type}），文件已保存为 {bad.name}")

        os.replace(temp, target)
        self.final_path = target
        self.directory = target.parent
        self.filename = target.name
        remove_dir(self.workspace)

        self._downloaded = self.total or merged
        self.mark_done()
        open_when_done(self._settings, self.directory)

    # ---------------------------------------------------------------- 工具
    def _headers(self) -> dict[str, str]:
        return build_headers(str(self._settings.get("user_agent") or ""), self.headers)

    def _segment_complete(self, segment: Segment) -> bool:
        if segment.expected is None:
            return False
        part = self.workspace / segment.part_name
        return part.exists() and part.stat().st_size == segment.expected

    def _sync_segment_progress(self) -> None:
        assert self._manifest is not None
        self._seg_done = []
        for segment in self._manifest.segments:
            part = self.workspace / segment.part_name
            size = part.stat().st_size if part.exists() else 0
            if segment.expected is not None:
                size = min(size, segment.expected)
            self._seg_done.append(size)
        self._downloaded = sum(self._seg_done)
        self._last_bytes = self._downloaded


def _hasher(kind: str | None):
    if not kind or kind == "none":
        return None
    try:
        return hashlib.new(kind)
    except ValueError:
        return None
