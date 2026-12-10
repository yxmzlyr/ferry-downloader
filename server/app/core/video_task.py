"""视频页面任务：把「页面链接」交给 yt-dlp 内部下载 + ffmpeg 合并。

适用于音视频分离的源（如 B 站），这类源拿不到单一直链，必须由 yt-dlp
自己完成「下载视频流 + 下载音频流 + ffmpeg 合并」。直链型源不经过这里
（仍在 extractor 提取阶段就转成普通 http/hls 任务）。

进度/暂停桥接：
- yt-dlp 是同步库，下载在线程池里跑，进度经回调写回本任务；
- 秒停：progress hook 里一旦发现取消信号就抛异常，yt-dlp 当场中断下载。
"""
from __future__ import annotations

import asyncio
from typing import Any

from .base_task import BaseTask
from .errors import DownloadError, Stopped
from .extractor import download
from .probe import sanitize_filename
from .task_utils import open_when_done


class VideoTask(BaseTask):
    kind = "video"

    def __init__(self, record: dict[str, Any], **kwargs: Any) -> None:
        super().__init__(record, **kwargs)
        self._cancelled = False
        if self.status == "done":
            candidate = self.directory / self.filename
            if candidate.exists():
                self.final_path = candidate

    # ---------------------------------------------------------------- 快照
    def meta_payload(self) -> dict[str, Any]:
        return {
            "unit": "byte",
            "extractor": "yt-dlp",
            "quality": self.extra.get("quality") or "best",
        }

    # ---------------------------------------------------------------- 生命周期
    async def _run(self) -> None:
        try:
            self.status = "downloading"
            self._persist(status="downloading")
            self._cancelled = False

            def on_progress(downloaded: int, total: int, speed: int = 0) -> None:
                # 进度回调来自下载线程，直接写回任务字段（GIL 保护下的简单赋值）
                if total:
                    self.total = total
                self._downloaded = downloaded
                if speed > 0:
                    self.speed = int(speed)
                    self._last_bytes = downloaded

            def is_cancelled() -> bool:
                return self._cancelled or self.stop.is_set()

            future = download(
                url=self.url,
                directory=str(self.directory),
                filename=self.filename,
                user_agent=str(self._settings.get("user_agent") or ""),
                progress=on_progress,
                cancel=is_cancelled,
                cookies_browser=str(self._settings.get("cookie_browser") or "") or None,
                proxy=str(self._settings.get("proxy") or "") or None,
                connections=self.connections or 8,
                cookie_file=str(self._settings.get("cookie_file") or "") or None,
                youtube_guest=bool(self._settings.get("youtube_guest", True)),
                quality=str(self.extra.get("quality") or "best"),
            )
            # 秒停已由 extractor 的 progress hook 保证：cancel() 返回 True 时 hook
            # 会抛异常中断 yt-dlp。这里只需等待 future 结束，无需再做复杂轮询。
            result = await future
            if not result.ok:
                if "已取消" in result.error:
                    self.status = "paused"
                    self._persist(status="paused", downloaded=self._downloaded)
                    return
                raise DownloadError(result.error or "视频下载失败")

            self.final_path = result.final_path
            if self.final_path:
                self.filename = self.final_path.name
                self.directory = self.final_path.parent
            self.total = result.total or self._downloaded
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

    async def pause(self) -> None:
        self._cancelled = True
        await super().pause()

    async def cancel(self) -> None:
        self._cancelled = True
        await super().cancel()
