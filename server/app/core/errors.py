"""下载流程中的领域异常。"""
from __future__ import annotations


class DownloadError(Exception):
    """可展示给用户的下载失败。"""


class RangeUnsupported(DownloadError):
    def __init__(self) -> None:
        super().__init__("服务器未按分段请求返回数据，已回退单连接下载")


class Stopped(Exception):
    """用户暂停/取消导致的主动中断，不视为错误。"""
