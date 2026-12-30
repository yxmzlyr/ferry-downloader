"""任务工作区清单：记录切片布局与源文件指纹，支撑断点续传。"""
from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from itertools import count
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


@contextmanager
def merge_path(directory: Path) -> Iterator[Path]:
    """每个任务独占一个临时文件，合并失败时只清理自己的文件。"""
    with tempfile.NamedTemporaryFile(dir=directory, prefix=".ferry-", suffix=".part", delete=False) as f:
        temp = Path(f.name)
    try:
        yield temp
    finally:
        temp.unlink(missing_ok=True)


def publish_file(temp: Path, filename: str) -> Path:
    """在合并完成后抢占成品名，同名任务和已有文件均不覆盖。"""
    if not filename or Path(filename).name != filename or filename in (".", ".."):
        raise ValueError("无效的成品文件名")
    base = temp.with_name(filename)
    for index in count():
        target = base if not index else base.with_name(f"{base.stem} ({index}){base.suffix}")
        if target.exists():
            continue
        try:
            if os.name == "nt":
                temp.rename(target)  # Windows 禁止覆盖已存在的目标。
            else:
                os.link(temp, target)  # 同目录硬链接，临时名由 merge_path 清理。
            return target
        except FileExistsError:
            continue
