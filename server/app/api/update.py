"""软件自更新接口。"""
from __future__ import annotations

import asyncio
import os
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ..core import updater

router = APIRouter(prefix="/api/update", tags=["update"])


class ImportRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class DownloadRequest(BaseModel):
    version: str | None = Field(default=None, max_length=64)


class PickRequest(BaseModel):
    version: str = Field(min_length=1, max_length=64)


class CheckRequest(BaseModel):
    source: str | None = Field(default=None, max_length=8192)


@router.get("")
async def read_status() -> dict:
    return updater.status()


@router.post("/check")
async def check(request: Request, payload: CheckRequest | None = None) -> dict:
    engine = request.app.state.engine
    if payload and payload.source is not None:
        cleaned = payload.source.strip()
        engine.settings_repo.patch({"update_source": cleaned})
        source = cleaned or engine.resolve_update_source()
    else:
        source = engine.resolve_update_source()
    if not source:
        return updater.status() | {
            "error": "尚未配置更新源：在设置里填写 manifest 地址、点「导入」选择清单文件，"
            "或把 update-source.json 放进数据目录",
        }
    return await updater.check(source, engine.client)


@router.post("/import")
async def import_source(payload: ImportRequest, request: Request) -> dict[str, Any]:
    """校验并采用一个本地 manifest 文件作为更新源。"""
    result = updater.import_source(payload.path)
    if not result.get("ok"):
        return result
    engine = request.app.state.engine
    engine.settings_repo.patch({"update_source": result["path"]})
    return result | {"settings": engine.settings()}


@router.post("/pick")
async def pick(payload: PickRequest) -> dict:
    return updater.pick(payload.version)


@router.post("/download")
async def download(request: Request, payload: DownloadRequest | None = None) -> dict:
    return await updater.download(
        request.app.state.engine.client,
        payload.version if payload else None,
    )


@router.post("/apply")
async def apply() -> dict:
    result = updater.apply()
    if result.get("stage") == "applying":
        async def bye() -> None:
            await asyncio.sleep(1.5)
            os._exit(0)

        asyncio.create_task(bye())
    return result
