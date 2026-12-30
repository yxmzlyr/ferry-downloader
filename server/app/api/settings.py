"""设置读写。改动立即作用到限速器与调度器，无需重启。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from ..core.engine import Engine
from ..models import SettingsPatch
from .directories import download_directory

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _engine(request: Request) -> Engine:
    return request.app.state.engine


@router.get("")
async def read_settings(request: Request) -> dict:
    return _engine(request).settings()


@router.patch("")
async def patch_settings(request: Request, payload: SettingsPatch) -> dict:
    engine = _engine(request)
    changes = payload.model_dump(exclude_none=True)
    if "download_dir" in changes:
        changes["download_dir"] = str(await download_directory(changes["download_dir"]))
    if "update_source" in changes:
        changes["update_source"] = str(changes["update_source"] or "").strip()
    try:
        return await engine.update_settings(changes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
