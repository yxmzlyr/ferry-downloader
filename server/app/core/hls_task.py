"""HLS(m3u8) 任务：抓分片、按需解密、合并成单个媒体文件。"""
from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path
from urllib.parse import urlparse

import httpx

from . import manifest as mf
from .base_task import BaseTask
from .errors import DownloadError, Stopped
from .fsutil import remove_dir
from .hls import HlsSegment, Playlist, decrypt, fetch_bytes, fetch_playlist
from .probe import build_headers
from .task_utils import open_when_done

class HlsTask(BaseTask):
    kind = "hls"

    def __init__(self, record, **kwargs) -> None:
        super().__init__(record, **kwargs)
        self._playlist: Playlist | None = None
        self._keys: dict[str, bytes] = {}
        self._done: set[int] = set()
        self._bytes = 0
        self._content_length = 0
        if self.status == "done":
            candidate = self.directory / self.filename
            if candidate.exists():
                self.final_path = candidate

    # ---------------------------------------------------------------- 快照
    def segment_payload(self):
        if not self._playlist:
            return []
        return [
            {
                "index": segment.index,
                "start": 0,
                "end": 0,
                "done": 1 if segment.index in self._done else 0,
                "size": 1,
                "label": f"第 {segment.index + 1} 片 · {segment.duration:.1f}s",
            }
            for segment in self._playlist.segments
        ]

    def meta_payload(self):
        duration = self._playlist.duration if self._playlist else 0
        return {
            "unit": "segment",
            "duration": round(duration, 1),
            "bytes": self._bytes,
            "segments": len(self._playlist.segments) if self._playlist else 0,
        }

    def sample_speed(self, dt: float) -> None:
        if self.status != "downloading":
            self._last_bytes = self._bytes
            self.speed = 0
            return
        delta = max(self._bytes - self._last_bytes, 0)
        self._last_bytes = self._bytes
        if dt > 0:
            instant = int(delta / dt)
            self.speed = instant if self.speed == 0 else int(self.speed * 0.55 + instant * 0.45)

    # ---------------------------------------------------------------- 主流程
    async def _run(self) -> None:
        try:
            self.status = "probing"
            self._persist(status="probing")
            await self._prepare()
            self.status = "downloading"
            self._persist(status="downloading")
            await self._download_all()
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

    async def _prepare(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        playlist = await fetch_playlist(self._client, self.url, self._headers())

        marker = self.workspace / "playlist.json"
        signature = f"{len(playlist.segments)}|{playlist.duration:.1f}"
        if marker.exists() and marker.read_text("utf-8") != signature:
            remove_dir(self.workspace)
            marker.parent.mkdir(parents=True, exist_ok=True)
        self.workspace.mkdir(parents=True, exist_ok=True)
        marker.write_text(signature, "utf-8")

        self._playlist = playlist
        self.total = len(playlist.segments)
        if not self.filename or self.filename in ("download", "index.m3u8", "playlist.m3u8"):
            self.filename = _guess_name(self.url, playlist.init_uri)
        if not Path(self.filename).suffix:
            self.filename += ".mp4" if playlist.init_uri else ".ts"

        self._done = {
            index for index in range(self.total) if self._part_path(index).exists()
        }
        self._downloaded = len(self._done)
        self._bytes = sum(self._part_path(i).stat().st_size for i in self._done)
        self._persist(total=self.total, downloaded=self._downloaded, filename=self.filename)

    async def _download_all(self) -> None:
        assert self._playlist is not None
        pending: asyncio.Queue[int] = asyncio.Queue()
        for segment in self._playlist.segments:
            if segment.index not in self._done:
                pending.put_nowait(segment.index)
        if pending.empty():
            return
        workers = max(1, min(self.connections, pending.qsize()))
        results = await asyncio.gather(
            *(self._worker(pending) for _ in range(workers)), return_exceptions=True
        )
        for result in results:
            if isinstance(result, BaseException) and not isinstance(result, Stopped):
                raise result

    async def _worker(self, pending: asyncio.Queue) -> None:
        assert self._playlist is not None
        while True:
            try:
                index = pending.get_nowait()
            except asyncio.QueueEmpty:
                return
            if self.stop.is_set():
                raise Stopped
            segment = self._playlist.segments[index]
            try:
                data = await self._fetch_segment(segment)
                if data:
                    # HLS 与直链共用同一套全局/单任务限速
                    await self.limiter.consume(len(data))
            except BaseException:
                self.stop.set()
                raise
            temp = self._part_path(index).with_suffix(".tmp")
            temp.write_bytes(data)
            os.replace(temp, self._part_path(index))
            self._bytes += len(data)
            self._done.add(index)
            self._downloaded = len(self._done)

    async def _fetch_segment(self, segment: HlsSegment) -> bytes:
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                data = await fetch_bytes(self._client, segment.uri, self._headers())
                if segment.key_uri:
                    key = await self._key_for(segment.key_uri)
                    data = decrypt(data, key, segment.iv, segment.sequence)
                return data
            except (httpx.HTTPError, DownloadError) as exc:
                last_error = exc
                await asyncio.sleep(0.6 * (attempt + 1))
        raise DownloadError(f"第 {segment.index + 1} 片下载失败：{last_error}")

    async def _key_for(self, uri: str) -> bytes:
        cached = self._keys.get(uri)
        if cached:
            return cached
        response = await self._client.get(uri, headers=self._headers())
        if response.status_code >= 400 or len(response.content) != 16:
            raise DownloadError("无法获取解密密钥")
        self._keys[uri] = response.content
        return response.content

    async def _merge(self) -> None:
        assert self._playlist is not None
        target = mf.unique_path(self.directory, self.filename)
        temp = target.with_name(target.name + ".part")
        with open(temp, "wb") as sink:
            if self._playlist.init_uri:
                init = await self._keyed_bytes(self._playlist.init_uri)
                if init:
                    sink.write(init)
            for segment in self._playlist.segments:
                part = self._part_path(segment.index)
                if not part.exists():
                    raise DownloadError(f"缺少第 {segment.index + 1} 片，请重新下载")
                with open(part, "rb") as source:
                    shutil.copyfileobj(source, sink, 1024 * 1024)
        os.replace(temp, target)
        self.final_path = target
        self.directory = target.parent
        self.filename = target.name
        self.total = self.total or len(self._playlist.segments)
        self._downloaded = self.total
        remove_dir(self.workspace)
        self.mark_done()
        open_when_done(self._settings, self.directory)

    async def _keyed_bytes(self, uri: str) -> bytes:
        """EXT-X-MAP 的初始化段也可能被加密，按分片同等规则处理。"""
        data = await fetch_bytes(self._client, uri, self._headers())
        first = self._playlist.segments[0] if self._playlist and self._playlist.segments else None
        if first and first.key_uri:
            key = await self._key_for(first.key_uri)
            try:
                return decrypt(data, key, first.iv, first.sequence)
            except Exception:
                return data
        return data

    # ---------------------------------------------------------------- 工具
    def _headers(self) -> dict[str, str]:
        return build_headers(str(self._settings.get("user_agent") or ""), self.headers)

    def _part_path(self, index: int) -> Path:
        return self.workspace / f"seg-{index:05d}.bin"


def _guess_name(url: str, init_uri: str) -> str:
    path = urlparse(url).path.rstrip("/")
    stem = Path(path).stem or "video"
    if stem.lower() in ("index", "playlist", "master", "manifest", "chunklist"):
        parent = Path(path).parent.name or "video"
        stem = parent
    return stem
