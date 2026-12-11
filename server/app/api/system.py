"""系统侧辅助能力：磁盘余量、打开目录/文件、原生选择文件夹。"""
from __future__ import annotations

import asyncio
import os
import platform
import shutil
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from ..config import APP_VERSION
from ..core.extractor import detect_local_proxy
from ..core.osopen import open_path, reveal_path

router = APIRouter(prefix="/api/system", tags=["system"])


@router.get("/ping")
async def ping() -> dict:
    """启动页探针：只回答「服务起来了没」，不含任何数据。"""
    return {"ok": True}


@router.get("/overview")
async def overview(request: Request) -> dict:
    directory = Path(request.app.state.engine.settings()["download_dir"]).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(directory)
    return {
        "version": APP_VERSION,
        "platform": platform.system(),
        "download_dir": str(directory),
        "disk": {"total": usage.total, "free": usage.free},
        "detected_proxy": detect_local_proxy(),
    }


@router.post("/detect-proxy")
async def detect_proxy() -> dict:
    return await asyncio.to_thread(detect_local_proxy)


@router.post("/reveal")
async def reveal(payload: dict) -> dict:
    target = _existing(payload.get("path"))
    reveal_path(target)
    return {"ok": True}


@router.post("/open")
async def open_file(payload: dict) -> dict:
    target = _existing(payload.get("path"))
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
async def pick_folder(payload: dict) -> dict:
    initial = str(payload.get("initial") or "")
    try:
        chosen = await asyncio.to_thread(_ask_directory, initial)
    except Exception as exc:  # 无 GUI 环境时让前端退回手动输入
        raise HTTPException(status_code=501, detail=f"当前环境无法打开系统对话框：{exc}") from exc
    return {"path": chosen or None}


@router.post("/pick-file")
async def pick_file(payload: dict) -> dict:
    initial = str(payload.get("initial") or "")
    patterns = str(payload.get("patterns") or "*.txt")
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
