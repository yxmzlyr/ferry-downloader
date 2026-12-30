"""设置读写。改动立即作用到限速器与调度器，无需重启。"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request

from ..core.engine import Engine
from ..models import SettingsPatch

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
        text = str(changes["download_dir"]).strip()
        if not text:
            raise HTTPException(status_code=400, detail="下载目录不能为空")
        directory = Path(text).expanduser()
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"下载目录不可用：{exc}") from exc
        if not directory.is_dir():
            raise HTTPException(status_code=400, detail="下载目录不是文件夹")
        changes["download_dir"] = str(directory)
    if "update_source" in changes:
        changes["update_source"] = str(changes["update_source"] or "").strip()
    if "proxy" in changes:
        raw_proxy = str(changes["proxy"] or "").strip()
        if raw_proxy and not raw_proxy.lower().startswith(("http://", "https://", "socks5://", "socks5h://")):
            raise HTTPException(
                status_code=400,
                detail="代理地址需以 http://、https://、socks5:// 或 socks5h:// 开头",
            )
        if raw_proxy:
            try:
                proxy = urlsplit(raw_proxy)
                if not proxy.hostname or any(c.isspace() for c in proxy.hostname) or proxy.port == 0:
                    raise ValueError
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="代理主机或端口无效") from exc
        changes["proxy"] = raw_proxy
    try:
        return await engine.update_settings(changes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
