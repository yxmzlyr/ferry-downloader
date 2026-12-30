"""系统侧辅助能力：磁盘余量、打开目录/文件、原生选择文件夹。"""
from __future__ import annotations

import asyncio
import os
import platform
import shutil
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..config import APP_VERSION, DATA_DIR
from ..core.extractor import detect_local_proxy
from ..core.osopen import open_path, reveal_path

router = APIRouter(prefix="/api/system", tags=["system"])


class PathRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class PickFolderRequest(BaseModel):
    initial: str = Field(default="", max_length=4096)


class PickFileRequest(BaseModel):
    initial: str = Field(default="", max_length=4096)
    patterns: str = Field(default="*.txt", max_length=256)


@router.get("/ping")
async def ping() -> dict:
    """启动页探针：只回答「服务起来了没」，不含任何数据。"""
    return {"ok": True}


def _disk_space(directory: Path) -> dict | None:
    try:
        if directory.is_dir():
            usage = shutil.disk_usage(directory)
            return {"total": usage.total, "free": usage.free}
    except (OSError, ValueError):
        pass
    return None


@router.get("/overview")
async def overview(request: Request) -> dict:
    directory = Path(request.app.state.engine.settings()["download_dir"])
    disk, proxy = await asyncio.gather(
        asyncio.to_thread(_disk_space, directory), asyncio.to_thread(detect_local_proxy)
    )
    return {
        "version": APP_VERSION,
        "platform": platform.system(),
        "download_dir": str(directory),
        "disk": disk,
        "detected_proxy": proxy,
    }


@router.get("/health")
async def health(request: Request) -> dict:
    """本机诊断信息，不包含任务 URL、Cookie 或代理凭据。"""
    engine = request.app.state.engine
    try:
        database_ok = await asyncio.to_thread(engine.repo._db.health)  # noqa: SLF001
    except Exception:
        database_ok = False
    data_ok = DATA_DIR.exists() and os.access(DATA_DIR, os.W_OK)
    diagnostics = engine.diagnostics()
    loops_ok = all(diagnostics["background_loops"].values()) and not diagnostics["stopping"]
    return {
        "ok": database_ok and data_ok and loops_ok,
        "version": APP_VERSION,
        "database": "ok" if database_ok else "error",
        "data_directory": "writable" if data_ok else "unavailable",
        "engine": diagnostics,
    }


@router.post("/detect-proxy")
async def detect_proxy() -> dict:
    return await asyncio.to_thread(detect_local_proxy)


@router.get("/clipboard")
async def read_clipboard() -> dict:
    return {"text": await asyncio.to_thread(_read_windows_clipboard)}


def _read_windows_clipboard() -> str:
    if platform.system() != "Windows":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = ctypes.c_void_p
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = wintypes.BOOL

        CF_UNICODETEXT = 13
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        if not user32.OpenClipboard(None):
            return ""
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr) or ""
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except Exception:
        return ""


@router.post("/reveal")
async def reveal(payload: PathRequest) -> dict:
    text = payload.path.strip()
    if not text:
        raise HTTPException(status_code=400, detail="缺少路径")
    target = Path(text).expanduser()
    if not target.exists():
        if target.parent.exists():
            target = target.parent
        else:
            raise HTTPException(status_code=404, detail="路径不存在")
    reveal_path(target)
    return {"ok": True}


@router.post("/open")
async def open_file(payload: PathRequest) -> dict:
    target = _existing(payload.path)
    if not target.is_file():
        raise HTTPException(status_code=400, detail="该路径不是文件")
    open_path(target)
    return {"ok": True}


@router.post("/quit")
async def quit_app(request: Request) -> dict:
    engine = request.app.state.engine

    async def bye() -> None:
        # 先给活动任务一个收尾的机会（保存断点），再退出进程
        await asyncio.sleep(0.3)
        try:
            await asyncio.wait_for(engine.stop(), timeout=3)
        except Exception:
            pass
        os._exit(0)

    asyncio.create_task(bye())
    return {"ok": True}


@router.post("/pick-folder")
async def pick_folder(payload: PickFolderRequest) -> dict:
    initial = payload.initial
    try:
        chosen = await asyncio.to_thread(_ask_directory, initial)
    except Exception as exc:  # 无 GUI 环境时让前端退回手动输入
        raise HTTPException(status_code=501, detail=f"当前环境无法打开系统对话框：{exc}") from exc
    return {"path": chosen or None}


@router.post("/pick-file")
async def pick_file(payload: PickFileRequest) -> dict:
    initial = payload.initial
    patterns = payload.patterns
    try:
        chosen = await asyncio.to_thread(_ask_file, initial, patterns)
    except Exception as exc:
        raise HTTPException(status_code=501, detail=f"当前环境无法打开系统对话框：{exc}") from exc
    return {"path": chosen or None}


def _existing(raw: object) -> Path:
    text = str(raw or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="缺少路径")
    target = Path(text).expanduser()
    if not target.exists():
        raise HTTPException(status_code=404, detail="路径不存在")
    return target


def _ask_directory(initial: str) -> str | None:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return filedialog.askdirectory(initialdir=initial or None) or None
    finally:
        root.destroy()


def _ask_file(initial: str, patterns: str = "*.txt") -> str | None:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        init_dir = str(Path(initial).expanduser().parent) if initial else None
        return filedialog.askopenfilename(
            initialdir=init_dir,
            filetypes=[("选择文件", patterns), ("所有文件", "*.*")],
        ) or None
    finally:
        root.destroy()
