"""任务工作区清单：记录切片布局与源文件指纹，支撑断点续传。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from .fsutil import remove_dir

from .segment import Segment

MANIFEST_NAME = "manifest.json"
VERSION = 1


class Manifest:
    def __init__(self, total: int, etag: str | None, segments: list[Segment]) -> None:
        self.total = total
        self.etag = etag
        self.segments = segments

    def to_dict(self) -> dict:
        return {
            "version": VERSION,
            "total": self.total,
            "etag": self.etag,
            "segments": [segment.to_dict() for segment in self.segments],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Manifest":
        return cls(
            total=int(data.get("total") or 0),
            etag=data.get("etag"),
            segments=[Segment.from_dict(item) for item in data.get("segments", [])],
        )


def workspace_for(root: Path, task_id: str) -> Path:
    return root / task_id


def load_manifest(workspace: Path) -> Manifest | None:
    path = workspace / MANIFEST_NAME
    if not path.exists():
        return None
    try:
        return Manifest.from_dict(json.loads(path.read_text("utf-8")))
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None


def save_manifest(workspace: Path, manifest: Manifest) -> None:
    workspace.mkdir(parents=True, exist_ok=True)
    path = workspace / MANIFEST_NAME
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2), "utf-8")
    os.replace(temp, path)


def reset_workspace(workspace: Path) -> None:
    if workspace.exists():
        remove_dir(workspace)
    workspace.mkdir(parents=True, exist_ok=True)


def unique_path(directory: Path, filename: str) -> Path:
    """同名文件自动加序号，绝不覆盖已有文件。"""
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    for index in range(1, 1000):
        alternative = directory / f"{stem} ({index}){suffix}"
        if not alternative.exists():
            return alternative
    return directory / f"{stem}-{os.getpid()}{suffix}"
