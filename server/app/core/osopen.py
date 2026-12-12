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


def _win_reveal_file(target: Path) -> bool:
    """使用 Win32 Shell API 精确定位并选中文件，避开 explorer /select, 引号与逗号解析坑。"""
    try:
        import ctypes
        from ctypes import wintypes

        ole32 = ctypes.windll.ole32
        shell32 = ctypes.windll.shell32
        ole32.CoInitialize.argtypes = [ctypes.c_void_p]
        ole32.CoInitialize.restype = ctypes.c_long
        shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
        shell32.ILCreateFromPathW.restype = ctypes.c_void_p
        shell32.SHOpenFolderAndSelectItems.argtypes = [
            ctypes.c_void_p,
            wintypes.UINT,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
        shell32.ILFree.argtypes = [ctypes.c_void_p]
        shell32.ILFree.restype = None

        ole32.CoInitialize(None)
        pidl = shell32.ILCreateFromPathW(str(target))
        if not pidl:
            return False
        try:
            hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
            return hr == 0
        finally:
            shell32.ILFree(pidl)
    except Exception:
        return False


def reveal_path(target: Path) -> None:
    if os.name == "nt":
        resolved = target.resolve()
        if resolved.is_file():
            if not _win_reveal_file(resolved):
                subprocess.Popen(f'explorer /select,"{resolved}"')
        else:
            os.startfile(str(resolved))  # type: ignore[attr-defined]
    elif platform.system() == "Darwin":
        subprocess.Popen(["open", "-R" if target.is_file() else "", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target.parent if target.is_file() else target)])
