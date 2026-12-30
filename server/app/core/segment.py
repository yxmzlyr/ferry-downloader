"""分段规划与切片描述。"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..config import MIN_SEGMENT_SIZE
from .errors import DownloadError


def parse_content_range(value: str, offset: int) -> tuple[int, int | None]:
    """校验 206 的实际起点，返回含尾字节位置和资源总长。"""
    match = re.fullmatch(r"bytes\s+([0-9]+)-([0-9]+)/([0-9]+|\*)", value.strip(), re.I)
    if not match:
        raise DownloadError("分段响应缺少有效的 Content-Range")
    start, end = int(match[1]), int(match[2])
    total = None if match[3] == "*" else int(match[3])
    if start != offset or end < start or (total is not None and end >= total):
        raise DownloadError("分段响应与请求的字节范围不一致")
    return end, total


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
        index, start, end = data["index"], data["start"], data["end"]
        if type(index) is not int or type(start) is not int:
            raise ValueError("切片编号或起点无效")
        if end is not None and (type(end) is not int or end < start):
            raise ValueError("切片终点无效")
        return cls(index=index, start=start, end=end)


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
