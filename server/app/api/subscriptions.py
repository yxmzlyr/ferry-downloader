"""RSS 订阅接口：增删改查 + 手动触发一次检查。"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request

from ..core.engine import Engine
from ..core.errors import DownloadError
from ..core.url_policy import validate_public_http_url
from ..models import SubscriptionCreate, SubscriptionPatch
from ..store.repo import SubscriptionRepo

router = APIRouter(prefix="/api/subscriptions", tags=["subscriptions"])


def _engine(request: Request) -> Engine:
    return request.app.state.engine


def _repo(request: Request) -> SubscriptionRepo:
    return _engine(request).sub_repo


def _decorate(sub: dict[str, Any]) -> dict[str, Any]:
    interval = int(sub["interval_min"]) * 60
    last = sub["last_check"] or 0
    sub["next_check"] = 0 if not sub["enabled"] else int(last + interval) if last else 0
    sub["remaining"] = max(0, int(last + interval - time.time())) if sub["enabled"] and last else 0
    sub["seen"] = len(sub["seen"])
    return sub


@router.get("")
async def list_subscriptions(request: Request) -> list[dict[str, Any]]:
    return [_decorate(sub) for sub in _repo(request).list()]


@router.post("")
async def create_subscription(request: Request, payload: SubscriptionCreate) -> dict[str, Any]:
    data = payload.model_dump()
    try:
        url = await validate_public_http_url(data["url"])
    except DownloadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    directory = Path(
        str(data.get("directory") or _engine(request).settings()["download_dir"])
    ).expanduser()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"保存目录不可用：{exc}") from exc
    if not directory.is_dir():
        raise HTTPException(status_code=400, detail="保存目录不是文件夹")
    sub = _repo(request).create(
        {
            "name": str(data.get("name") or "").strip() or "未命名订阅",
            "url": url,
            "directory": str(directory),
            "keywords": data.get("keywords") or "",
            "interval_min": data["interval_min"],
            "enabled": data["enabled"],
        }
    )
    return _decorate(sub)


@router.patch("/{sub_id}")
async def update_subscription(request: Request, sub_id: str, payload: SubscriptionPatch) -> dict[str, Any]:
    if not _repo(request).get(sub_id):
        raise HTTPException(status_code=404, detail="订阅不存在")
    data = payload.model_dump(exclude_unset=True)
    if data.get("url") is not None:
        try:
            data["url"] = await validate_public_http_url(data["url"])
        except DownloadError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if "directory" in data:
        directory = Path(str(data.get("directory") or "").strip()).expanduser()
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"保存目录不可用：{exc}") from exc
        data["directory"] = str(directory)
    sub = _repo(request).update(
        sub_id,
        **data,
    )
    if not sub:
        raise HTTPException(status_code=404, detail="订阅不存在")
    return _decorate(sub)


@router.delete("/{sub_id}")
async def delete_subscription(request: Request, sub_id: str) -> dict[str, bool]:
    _repo(request).delete(sub_id)
    return {"ok": True}


@router.post("/{sub_id}/check")
async def check_now(request: Request, sub_id: str) -> dict[str, Any]:
    engine = _engine(request)
    sub = _repo(request).get(sub_id)
    if not sub:
        raise HTTPException(status_code=404, detail="订阅不存在")
    try:
        created = await engine.check_subscription(sub)
    except DownloadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=400, detail=f"订阅获取失败：{type(exc).__name__}"
        ) from exc
    except DownloadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"created": created, "subscription": _decorate(_repo(request).get(sub_id))}
