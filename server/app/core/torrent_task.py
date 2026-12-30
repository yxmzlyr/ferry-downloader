"""BT / 磁力任务：交给 libtorrent，进度以字节计，完成后立即停止做种。"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from .base_task import BaseTask
from .errors import DownloadError, Stopped
from .probe import sanitize_filename
from .task_utils import open_when_done
from .torrent import MAGNET_PREFIX, TorrentEngine


class TorrentTask(BaseTask):
    kind = "torrent"

    def __init__(self, record: dict[str, Any], *, torrent_engine: TorrentEngine, **kwargs: Any) -> None:
        super().__init__(record, **kwargs)
        self._engine = torrent_engine
        self._handle: Any = None
        self._metadata = False
        self._peers = 0
        self._seeds = 0
        self._upload = 0
        if self.status == "done":
            candidate = self.directory / self.filename
            if candidate.exists():
                self.final_path = candidate

    # ---------------------------------------------------------------- 快照
    def meta_payload(self) -> dict[str, Any]:
        if self.status == "done":
            stage = "done"
        else:
            stage = "downloading" if self._metadata else "metadata"
        return {
            "stage": stage,
            "peers": self._peers,
            "seeds": self._seeds,
            "upload_rate": self._upload,
        }

    # ---------------------------------------------------------------- 生命周期
    async def pause(self) -> None:
        await super().pause()
        self._engine.pause(self.id)

    async def cancel(self) -> None:
        await super().cancel()
        self._engine.pause(self.id)

    def dispose(self, delete_files: bool = False) -> None:
        self._engine.remove(self.id, delete_files)

    # ---------------------------------------------------------------- 主流程
    async def _run(self) -> None:
        try:
            if self._engine.status(self.id) is None:
                self.status = "probing"
                self._persist(status="probing")
                await self._attach()
            else:
                # 等待调度名额期间，已有的 BT 句柄必须保持暂停。
                self._engine.resume(self.id)
            self.status = "downloading"
            self._persist(status="downloading")

            while not self.stop.is_set():
                state = self._engine.status(self.id)
                if state is None:
                    raise DownloadError("BT 任务已从引擎中移除")
                self._ingest(state)
                if state["finished"]:
                    await self._finish(state)
                    return
                await asyncio.sleep(0.5)
            self.status = "paused"
            self._persist(status="paused", downloaded=self._downloaded)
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

    async def _attach(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.url.startswith(MAGNET_PREFIX):
            self._engine.add_magnet(self.id, self.url, self.directory, self._settings)
            return
        if self.url.lower().startswith(("http://", "https://")):
            response = await self._client.get(self.url, headers=self._headers())
            if response.status_code >= 400:
                raise DownloadError(f"种子下载失败：HTTP {response.status_code}")
            self._engine.add_torrent_bytes(self.id, response.content, self.directory, self._settings)
            return
        path = Path(self.url)
        if path.exists():
            self._engine.add_torrent_bytes(self.id, path.read_bytes(), self.directory, self._settings)
            return
        raise DownloadError("只支持磁力链接、.torrent 网址或本地种子文件")

    def _ingest(self, state: dict[str, Any]) -> None:
        self._peers = state["peers"]
        self._seeds = state["seeds"]
        self._upload = state["upload_rate"]
        if state["has_metadata"] and not self._metadata:
            self._metadata = True
            self.total = state["total"]
            if state["name"]:
                # 种子元数据里的名字不可信，禁止借 ../ 写到下载目录之外
                self.filename = sanitize_filename(state["name"])
            self._persist(total=self.total, filename=self.filename)
        if state["total"]:
            self.total = state["total"]
        self._downloaded = state["done"]

    async def _finish(self, state: dict[str, Any]) -> None:
        self._engine.pause(self.id)
        self.total = state["total"] or self._downloaded
        self._downloaded = self.total
        self._peers = 0
        self._upload = 0
        target = self.directory / self.filename
        self.final_path = target if target.exists() else self.directory
        self.mark_done()
        open_when_done(self._settings, target if target.is_dir() else target.parent)
