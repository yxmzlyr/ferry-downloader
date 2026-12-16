"""任务相关接口：解析预览、创建、暂停/继续、删除、实时事件流。"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from ..core.creator import build_record, probe_link
from ..core import quark
from ..core.errors import DownloadError
from ..core.engine import Engine
from ..core.probe import build_headers
from ..models import ProbeRequest, TaskCreate, TaskPatch

router = APIRouter(prefix="/api", tags=["tasks"])


def _engine(request: Request) -> Engine:
    return request.app.state.engine


def _resolve_directory(raw: str | None, engine: Engine) -> Path:
    text = (raw or "").strip()
    directory = Path(text).expanduser() if text else Path(engine.settings()["download_dir"]).expanduser()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"保存目录不可用：{exc}") from exc
    return directory


def _client(request: Request):
    return _engine(request)._client  # noqa: SLF001 - 引擎持有共享连接池


async def _quark_cookie(settings: dict[str, Any]) -> str | None:
    cookie, _source, _error = await quark.effective_cookie(settings)
    return cookie or None


@router.post("/probe")
async def probe(request: Request, payload: ProbeRequest) -> dict[str, Any]:
    engine = _engine(request)
    settings = engine.settings()
    headers = build_headers(str(settings["user_agent"]), payload.headers)
    cookies_browser = str(settings.get("cookie_browser") or "") or None
    cookie_file = str(settings.get("cookie_file") or "") or None
    youtube_guest = bool(settings.get("youtube_guest", True))
    proxy = str(settings.get("proxy") or "") or None
    try:
        return await probe_link(
            _client(request),
            payload.url,
            headers,
            payload.mirrors[:8],
            cookies_browser,
            proxy,
            cookie_file,
            youtube_guest,
            direct_client=engine._direct_client,  # noqa: SLF001
            quark_cookie=await _quark_cookie(settings),
        )
    except DownloadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/tasks")
async def create_task(request: Request, payload: TaskCreate) -> dict[str, Any]:
    engine = _engine(request)
    directory = _resolve_directory(payload.directory, engine)
    settings = engine.settings()
    headers = build_headers(str(settings["user_agent"]), payload.headers)
    try:
        record = await build_record(
            engine.repo,
            client=_client(request),
            url=payload.url,
            mirrors=payload.mirrors[:8],
            directory=directory,
            filename=payload.filename,
            connections=payload.connections or int(settings["connections"]),
            headers=payload.headers,
            checksum_type=payload.checksum_type or settings["checksum_type"],
            checksum=payload.checksum,
            start=payload.start,
            cookies_browser=str(settings.get("cookie_browser") or "") or None,
            proxy=str(settings.get("proxy") or "") or None,
            cookie_file=str(settings.get("cookie_file") or "") or None,
            youtube_guest=bool(settings.get("youtube_guest", True)),
            quality=payload.quality,
            direct_client=engine._direct_client,  # noqa: SLF001
            quark_cookie=await _quark_cookie(settings),
        )
    except DownloadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    task = engine.create(record, autostart=payload.start)
    # 立即推送一次 SSE 快照，点击开始下载后卡片秒出，无需等下一个 500ms tick
    engine._broadcast(engine.snapshot())  # noqa: SLF001
    return task.snapshot()


@router.get("/tasks")
async def list_tasks(request: Request) -> dict[str, Any]:
    return _engine(request).snapshot()


@router.post("/tasks/pause-all")
async def pause_all_tasks(request: Request) -> dict[str, Any]:
    count = await _engine(request).pause_all()
    return {"ok": True, "count": count}


@router.post("/tasks/resume-all")
async def resume_all_tasks(request: Request) -> dict[str, Any]:
    count = await _engine(request).resume_all()
    return {"ok": True, "count": count}


@router.post("/tasks/retry-failed")
async def retry_failed_tasks(request: Request) -> dict[str, Any]:
    count = await _engine(request).retry_failed()
    return {"ok": True, "count": count}


@router.post("/tasks/clear-done")
async def clear_done_tasks(request: Request, delete_files: bool = False) -> dict[str, Any]:
    count = _engine(request).clear_done(delete_files=delete_files)
    return {"ok": True, "count": count}


@router.get("/tasks/{task_id}")
async def get_task(request: Request, task_id: str) -> dict[str, Any]:
    task = _engine(request).get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task.snapshot()


@router.patch("/tasks/{task_id}")
async def patch_task(request: Request, task_id: str, payload: TaskPatch) -> dict[str, Any]:
    engine = _engine(request)
    task = engine.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if payload.reset_speed_limit:
        task.set_speed_limit(None)
    elif payload.speed_limit is not None:
        task.set_speed_limit(payload.speed_limit)
    if payload.connections is not None:
        task.set_connections(payload.connections)
    return task.snapshot()


@router.post("/tasks/{task_id}/reprobe")
async def reprobe_task(request: Request, task_id: str) -> dict[str, Any]:
    engine = _engine(request)
    task = engine.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.active:
        raise HTTPException(status_code=409, detail="任务正在运行，请先暂停后再重新探测")
    settings = engine.settings()
    headers = build_headers(str(settings["user_agent"]), task.headers)
    cookies_browser = str(settings.get("cookie_browser") or "") or None
    proxy = str(settings.get("proxy") or "") or None
    try:
        info = await probe_link(_client(request), task.url, headers, task.mirrors[:8], cookies_browser, proxy)
    except DownloadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if info.get("total"):
        task.total = int(info["total"])
    if hasattr(task, "ranges") and "ranges" in info:
        task.ranges = bool(info["ranges"])
    if hasattr(task, "etag") and info.get("etag"):
        task.etag = info["etag"]
    if task.status == "error":
        task.error = None
        task.status = "paused"
    engine.repo.update(
        task.id,
        total=task.total,
        ranges=1 if getattr(task, "ranges", True) else 0,
        etag=getattr(task, "etag", None),
        last_modified=info.get("last_modified"),
        content_type=info.get("content_type"),
        status=task.status,
        error=task.error,
    )
    return {"task": task.snapshot(), "probe": info}


@router.post("/tasks/{task_id}/pause")
async def pause_task(request: Request, task_id: str) -> dict[str, Any]:
    engine = _engine(request)
    if not engine.get(task_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    await engine.pause(task_id)
    return engine.get(task_id).snapshot()  # type: ignore[union-attr]


@router.post("/tasks/{task_id}/resume")
async def resume_task(request: Request, task_id: str) -> dict[str, Any]:
    engine = _engine(request)
    if not engine.get(task_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    await engine.resume(task_id)
    return engine.get(task_id).snapshot()  # type: ignore[union-attr]


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(request: Request, task_id: str) -> dict[str, Any]:
    engine = _engine(request)
    if not engine.get(task_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    await engine.cancel(task_id)
    return engine.get(task_id).snapshot()  # type: ignore[union-attr]


@router.delete("/tasks/{task_id}")
async def delete_task(request: Request, task_id: str, delete_file: bool = False) -> dict[str, bool]:
    engine = _engine(request)
    task = engine.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.active:
        await engine.pause(task_id)
    engine.remove(task_id, delete_files=delete_file)
    return {"ok": True}


@router.get("/events")
async def events(request: Request) -> StreamingResponse:
    engine = _engine(request)

    async def stream():
        queue = engine.subscribe()
        try:
            yield _frame(engine.snapshot())
            while True:
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield _frame(payload)
        finally:
            engine.unsubscribe(queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _frame(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
