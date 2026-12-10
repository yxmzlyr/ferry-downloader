"""任务层的共用小工具。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .osopen import reveal_path


def open_when_done(settings: dict[str, Any], path: Path) -> None:
    if not settings.get("open_folder_when_done"):
        return
    try:
        reveal_path(path)
    except OSError:
        pass
