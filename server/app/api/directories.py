"""下载目录检查。网络盘或移动磁盘响应缓慢时让出事件循环。"""
from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import HTTPException

from ..config import prepare_directory


async def download_directory(raw: str | None, default: str = "") -> Path:
    text = (raw or "").strip() or default
    if not text:
        raise HTTPException(status_code=400, detail="下载目录不能为空")
    try:
        directory = Path(text).expanduser()
        await asyncio.to_thread(prepare_directory, directory)
        return directory
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=f"保存目录不可用：{exc}") from exc
