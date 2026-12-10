"""跨平台打开文件 / 定位文件，供接口层与下载完成后自动调用。"""
from __future__ import annotations

import os
import platform
import subprocess
from pathlib import Path


def open_path(target: Path) -> None:
    if os.name == "nt":
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif platform.system() == "Darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])


def reveal_path(target: Path) -> None:
    if os.name == "nt":
        subprocess.Popen(["explorer", f"/select,{target}"] if target.is_file() else ["explorer", str(target)])
    elif platform.system() == "Darwin":
        subprocess.Popen(["open", "-R" if target.is_file() else "", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target.parent if target.is_file() else target)])
