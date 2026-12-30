"""任务基类：所有下载类型共享的状态、生命周期、速度采样与持久化。

子类只关心 `_run()` 里的具体下载过程，以及 `segment_payload()` / `meta_payload()`
向界面补充的类型化数据。
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import httpx

from ..config import TASK_WORKSPACE
from ..store.repo import TaskRepo
from .errors import Stopped
from .throttle import ChainLimiter, RateLimiter

ACTIVE_STATES = {"probing", "downloading", "merging"}


class BaseTask:
    kind = "http"

    def __init__(
        self,
        record: dict[str, Any],
        *,
        repo: TaskRepo,
        settings: dict[str, Any],
        global_limiter: RateLimiter,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.id: str = record["id"]
        if not self.id or self.id in (".", "..") or Path(self.id).name != self.id:
            raise ValueError("任务标识无效")
        self.url: str = record["url"]
        self.mirrors: list[str] = list(record.get("mirrors") or [])
        self.filename: str = record["filename"]
        self.directory = Path(record["directory"])
        self.total: int = int(record.get("total") or 0)
        self.connections: int = int(record.get("connections") or 8)
        self.headers: dict[str, str] = dict(record.get("headers") or {})
        self.checksum_type: str | None = record.get("checksum_type")
        self.checksum: str | None = record.get("checksum")
        self.status: str = record.get("status") or "queued"
        self.error: str | None = record.get("error") if self.status == "error" else None
        self.final_path: Path | None = None
        self.created_at: float = float(record.get("created_at") or time.time())
        self.extra: dict[str, Any] = dict(record.get("meta") or {})

        self._repo = repo
        self._client = client
        self._settings = settings
        raw_limit = self.extra.get("speed_limit")
        self.speed_limit: int | None = int(raw_limit) if raw_limit is not None else None
        effective_limit = (
            self.speed_limit
            if self.speed_limit is not None
            else int(settings.get("task_speed_limit") or 0)
        )
        self._slow = RateLimiter(effective_limit)
        self.limiter = ChainLimiter(global_limiter, self._slow)

        self.stop = asyncio.Event()
        self._downloaded = int(record.get("downloaded") or 0)
        self._last_bytes = self._downloaded
        self.speed = 0
        self._runner: asyncio.Task | None = None
        self.workspace = TASK_WORKSPACE / self.id

    # ---------------------------------------------------------------- 只读状态
    def apply_settings(self, settings: dict[str, Any]) -> None:
        self._settings = settings
        effective_limit = (
            self.speed_limit
            if self.speed_limit is not None
            else int(settings.get("task_speed_limit") or 0)
        )
        self._slow.set_rate(effective_limit)

    def set_speed_limit(self, limit_kbps: int | None) -> None:
        if limit_kbps is None:
            self.speed_limit = None
            self.extra.pop("speed_limit", None)
        else:
            self.speed_limit = max(0, int(limit_kbps))
            self.extra["speed_limit"] = self.speed_limit
        effective_limit = (
            self.speed_limit
            if self.speed_limit is not None
            else int(self._settings.get("task_speed_limit") or 0)
        )
        self._slow.set_rate(effective_limit)
        self._persist(meta=self.extra)

    def set_connections(self, connections: int) -> None:
        self.connections = max(1, min(32, int(connections)))
        self._persist(connections=self.connections)

    @property
    def active(self) -> bool:
        return self.status in ACTIVE_STATES

    @property
    def downloaded(self) -> int:
        return self._downloaded

    def segment_payload(self) -> list[dict[str, Any]]:
        return []

    def meta_payload(self) -> dict[str, Any]:
        return {}

    def snapshot(self, *, details: bool = True) -> dict[str, Any]:
        remaining = max(self.total - self._downloaded, 0)
        eta = int(remaining / self.speed) if self.speed > 0 and remaining else None
        return {
            "id": self.id,
            "kind": self.kind,
            "url": self.url,
            "mirrors": self.mirrors,
            "filename": self.filename,
            "directory": str(self.directory),
            "total": self.total,
            "downloaded": self._downloaded,
            "status": self.status,
            "connections": self.connections,
            "speed_limit": self.speed_limit,
            "speed": self.speed,
            "eta": eta,
            "error": self.error,
            "checksum_type": self.checksum_type,
            "created_at": self.created_at,
            "segments": self.segment_payload() if details else [],
            "meta": self.meta_payload() if details else {},
            "path": str(self.final_path) if self.final_path else None,
        }

    def sample_speed(self, dt: float) -> None:
        if self.status not in ("downloading", "merging"):
            self._last_bytes = self._downloaded
            self.speed = 0
            return
        delta = max(self._downloaded - self._last_bytes, 0)
        self._last_bytes = self._downloaded
        if dt > 0:
            instant = int(delta / dt)
            self.speed = instant if self.speed == 0 else int(self.speed * 0.55 + instant * 0.45)

    # ---------------------------------------------------------------- 生命周期
    def start(self) -> asyncio.Task:
        if self._runner and not self._runner.done():
            return self._runner
        self.stop.clear()
        self.status = "probing"
        self._runner = asyncio.create_task(self._run_if_ready(), name=f"task-{self.id}")
        return self._runner

    async def _run_if_ready(self) -> None:
        # 获得名额后、协程第一次运行前也可能收到暂停或删除。
        if not self.stop.is_set():
            await self._run()

    async def pause(self) -> None:
        if self.status in ("done", "error", "cancelled", "paused") and not (
            self._runner and not self._runner.done()
        ):
            return
        self.stop.set()
        await self._join()
        if self.status != "done":
            self.status = "paused"
            self._persist(status="paused", downloaded=self._downloaded)

    async def cancel(self) -> None:
        if self.status == "done":
            return
        self.stop.set()
        await self._join()
        if self.status == "done":
            return
        self.status = "cancelled"
        self._persist(status="cancelled", downloaded=self._downloaded)

    def resume(self) -> None:
        """由引擎重新入队，避免绕过并发额度。"""
        if self.status not in ("paused", "cancelled", "error"):
            return
        self.error = None
        self.status = "queued"

    async def _join(self) -> None:
        if self._runner and not self._runner.done():
            try:
                await self._runner
            except asyncio.CancelledError:
                pass

    async def shutdown(self) -> None:
        await self.pause()

    async def run_to_end(self) -> None:
        await self._join()

    def dispose(self, delete_files: bool = False) -> None:
        """任务被移除时的资源清理钩子。"""

    async def _run(self) -> None:  # pragma: no cover - 由子类实现
        raise NotImplementedError

    async def _run_workers(self, count: int, worker: Callable[[], Coroutine[Any, Any, None]]) -> None:
        """停止或某个分片出错时，立即中断其余连接、退避和限速等待。"""
        if self.stop.is_set():
            raise Stopped
        workers = [asyncio.create_task(worker()) for _ in range(count)]
        group = asyncio.gather(*workers)
        stopping = asyncio.create_task(self.stop.wait())
        try:
            await asyncio.wait((group, stopping), return_when=asyncio.FIRST_COMPLETED)
            if self.stop.is_set():
                raise Stopped
            await group
        finally:
            stopping.cancel()
            for handle in workers:
                handle.cancel()
            # 所有分片关闭后，才允许回退单流或清理工作区。
            await asyncio.gather(group, stopping, *workers, return_exceptions=True)

    # ---------------------------------------------------------------- 工具
    def _headers(self) -> dict[str, str]:
        from .probe import build_headers

        return build_headers(str(self._settings.get("user_agent") or ""), self.headers)

    def mark_done(self) -> None:
        self.speed = 0
        self.status = "done"
        self._persist(
            status="done",
            downloaded=self._downloaded,
            total=self.total,
            filename=self.filename,
            directory=str(self.directory),
            finished_at=time.time(),
        )

    def _persist(self, **fields: Any) -> None:
        self._repo.update(self.id, **fields)
