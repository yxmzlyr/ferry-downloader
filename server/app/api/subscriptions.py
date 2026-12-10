"""RSS 订阅接口：增删改查 + 手动触发一次检查。"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request

from ..core.engine import Engine
from ..core.errors import DownloadError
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
async def create_subscription(request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    url = str(payload.get("url") or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="请填写 http/https 订阅地址")
    directory = Path(
        str(payload.get("directory") or _engine(request).settings()["download_dir"])
    ).expanduser()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"保存目录不可用：{exc}") from exc
    if not directory.is_dir():
        raise HTTPException(status_code=400, detail="保存目录不是文件夹")
    sub = _repo(request).create(
        {
            "name": str(payload.get("name") or "").strip() or "未命名订阅",
            "url": url,
            "directory": str(directory),
            "keywords": str(payload.get("keywords") or ""),
            "interval_min": max(5, int(payload.get("interval_min") or 30)),
            "enabled": bool(payload.get("enabled", True)),
        }
    )
    return _decorate(sub)


@router.patch("/{sub_id}")
async def update_subscription(request: Request, sub_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not _repo(request).get(sub_id):
        raise HTTPException(status_code=404, detail="订阅不存在")
    if "url" in payload:
        url = str(payload.get("url") or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="订阅地址必须是 http/https")
        payload["url"] = url
    if "interval_min" in payload:
        try:
            payload["interval_min"] = max(5, int(payload["interval_min"] or 30))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="检查间隔必须是整数分钟") from None
    if "directory" in payload:
        directory = Path(str(payload.get("directory") or "").strip()).expanduser()
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"保存目录不可用：{exc}") from exc
        payload["directory"] = str(directory)
    sub = _repo(request).update(
        sub_id,
        name=payload.get("name"),
        url=payload.get("url"),
        directory=payload.get("directory"),
        keywords=payload.get("keywords"),
        interval_min=payload.get("interval_min"),
        enabled=payload.get("enabled"),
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
            status_code=400, detail=f"订阅获取失败：{type(exc).__name__}: {exc}"
        ) from exc
    return {"created": created, "subscription": _decorate(_repo(request).get(sub_id))}
