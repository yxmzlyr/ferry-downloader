"""分段规划与切片描述。"""
from __future__ import annotations

from dataclasses import dataclass

from ..config import MIN_SEGMENT_SIZE


@dataclass(frozen=True)
class Segment:
    index: int
    start: int
    end: int | None  # inclusive；None 表示直到 EOF（单流）

    @property
    def expected(self) -> int | None:
        return None if self.end is None else self.end - self.start + 1

    @property
    def part_name(self) -> str:
        return f"seg-{self.index:04d}.bin"

    def to_dict(self) -> dict:
        return {"index": self.index, "start": self.start, "end": self.end}

    @classmethod
    def from_dict(cls, data: dict) -> "Segment":
        return cls(index=int(data["index"]), start=int(data["start"]), end=data["end"])


def plan_segments(total: int, connections: int) -> list[Segment]:
    """按体积切分。切片数取连接数的 2 倍：连接池按需取片，慢源不会拖住整条任务。"""
    if total <= 0:
        return [Segment(0, 0, None)]

    slots = max(1, min(connections, 32))
    max_by_size = max(1, total // MIN_SEGMENT_SIZE)
    count = max(1, min(slots * 2, max_by_size))

    if count == 1:
        return [Segment(0, 0, total - 1)]

    size = total // count
    segments: list[Segment] = []
    for index in range(count):
        start = index * size
        end = total - 1 if index == count - 1 else start + size - 1
        segments.append(Segment(index, start, end))
    return segments


def single_stream() -> list[Segment]:
    """单连接兜底：不带右边界，兼容忽略 Range 的服务器。"""
    return [Segment(0, 0, None)]
