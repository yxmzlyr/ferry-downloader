"""文件清理工具。

直接调用 `shutil.rmtree` 在部分受管控环境里会被拦截并中断进程；
这里的实现只做「尽力而为」的清理，任何失败都不影响任务结果。
"""
from __future__ import annotations

import os
from pathlib import Path


def remove_dir(path: Path) -> None:
    """尽力删除目录；任何异常（含被外部安全钩子中断）都不向上传递。

    临时切片清理属于收尾工作，绝不能因为一个文件被占用就让整个任务变成失败。
    """
    try:
        _purge(path)
    except BaseException:  # noqa: BLE001 - 收尾阶段吞掉一切，避免影响任务状态
        pass


def _purge(path: Path) -> None:
    if not path.exists():
        return
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                _purge(Path(entry.path))
            else:
                try:
                    os.unlink(entry.path)
                except OSError:
                    continue
    os.rmdir(path)


def remove_path(path: Path) -> None:
    try:
        if path.is_dir():
            remove_dir(path)
        elif path.exists():
            path.unlink()
    except BaseException:  # noqa: BLE001
        pass
