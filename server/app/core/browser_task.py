"""浏览器下载任务：交给系统 Edge 下载需要人机验证的网盘文件（蓝奏云兜底）。

复用 BaseTask 的生命周期 / 进度采样 / 持久化；下载动作由 browser_dl 在 worker 线程完成。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from . import browser_dl
from .base_task import BaseTask
from .errors import DownloadError, Stopped
from .task_utils import open_when_done


class BrowserTask(BaseTask):
    kind = "browser"

    def __init__(self, record: dict[str, Any], **kwargs: Any) -> None:
        super().__init__(record, **kwargs)
        if self.status == "done":
            candidate = self.directory / self.filename
            if candidate.exists():
                self.final_path = candidate

    def meta_payload(self) -> dict[str, Any]:
        return {"note": "浏览器下载（系统 Edge 过反爬）"}

    async def _run(self) -> None:
        try:
            self.status = "downloading"
            self._persist(status="downloading")

            target = self.directory / self.filename
            ok, message = await browser_dl.download(
                self.url,
                target,
                on_progress=self._gain,
                is_cancelled=self.stop.is_set,
            )
            if self.stop.is_set():
                self.status = "paused"
                self._persist(status="paused", downloaded=self._downloaded)
                return
            if not ok:
                raise DownloadError(message)

            self.final_path = target
            self.total = int(target.stat().st_size if target.exists() else self._downloaded)
            self._downloaded = self.total
            self.mark_done()
            open_when_done(self._settings, self.directory)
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

    def _gain(self, amount: int) -> None:
        self._downloaded += amount
