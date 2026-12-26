"""夸克网盘接口：扫码登录、导入浏览器 Cookie、分享目录浏览、批量加入下载队列。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ..core import quark
from ..core.engine import Engine
from ..core.probe import sanitize_filename
from ..core.quark import QuarkError
from ..models import QuarkDownloadRequest, QuarkImportRequest, QuarkListRequest

router = APIRouter(prefix="/api/quark", tags=["quark"])


def _engine(request: Request) -> Engine:
    return request.app.state.engine


def _proxy(settings: dict[str, Any]) -> str | None:
    return str(settings.get("proxy") or "").strip() or None


def _save_cookie(engine: Engine, cookie: str) -> None:
    engine.settings_repo.patch({"quark_cookie": quark._normalize_cookie(cookie)})
    engine.apply_settings()


def _resolve_directory(raw: str | None, engine: Engine) -> Path:
    text = (raw or "").strip()
    directory = Path(text).expanduser() if text else Path(engine.settings()["download_dir"]).expanduser()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"保存目录不可用：{exc}") from exc
    if not directory.is_dir():
        raise HTTPException(status_code=400, detail="保存目录不是文件夹")
    return directory


@router.get("/status")
async def quark_status(request: Request) -> dict[str, Any]:
    engine = _engine(request)
    settings = engine.settings()
    stored = str(settings.get("quark_cookie") or "").strip()
    if stored:
        return {
            "logged_in": True,
            "cookie_present": True,
            "source": "settings",
            "nickname": "",
            "message": "已保存夸克登录态",
        }
    cookie, source, error = await quark.effective_cookie(settings)
    if cookie:
        ok, nickname, err = await quark.validate_cookie(cookie, proxy=_proxy(settings))
        return {
            "logged_in": ok,
            "cookie_present": False,
            "source": source,
            "nickname": nickname,
            "message": ("已复用浏览器登录态" if source == "browser" else "已复用 Cookies 文件") if ok else (err or "登录态已失效"),
        }
    return {
        "logged_in": False,
        "cookie_present": False,
        "source": source,
        "nickname": "",
        "message": error or "尚未登录夸克网盘",
    }


@router.post("/login/qr")
async def quark_login_qr(request: Request) -> dict[str, Any]:
    settings = _engine(request).settings()
    try:
        return await quark.start_qr_login(proxy=_proxy(settings))
    except QuarkError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/login/qr/{session_id}")
async def quark_login_qr_poll(request: Request, session_id: str) -> dict[str, Any]:
    result = await quark.poll_qr_login(session_id)
    if result.get("status") == "success":
        session = quark._QR_SESSIONS.get(session_id) or {}
        cookie = str(session.get("cookie") or "")
        if cookie:
            _save_cookie(_engine(request), cookie)
            session["cookie"] = ""
    return result


@router.post("/login/import")
async def quark_login_import(request: Request, payload: QuarkImportRequest) -> dict[str, Any]:
    engine = _engine(request)
    settings = engine.settings()
    browser = (payload.browser or str(settings.get("cookie_browser") or "") or "edge").strip().lower()
    try:
        cookie = await quark.cookie_from_browser(browser)
    except QuarkError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    ok, nickname, error = await quark.validate_cookie(cookie, proxy=_proxy(settings))
    if not ok:
        raise HTTPException(
            status_code=400,
            detail=f"浏览器中的夸克登录态无效：{error or '请先在浏览器登录 pan.quark.cn'}",
        )
    _save_cookie(engine, cookie)
    return {
        "ok": True,
        "logged_in": True,
        "source": "browser",
        "nickname": nickname,
        "message": f"已从 {browser} 导入夸克登录态",
    }


@router.post("/logout")
async def quark_logout(request: Request) -> dict[str, Any]:
    engine = _engine(request)
    _save_cookie(engine, "")
    return {"ok": True}


@router.post("/list")
async def quark_list(request: Request, payload: QuarkListRequest) -> dict[str, Any]:
    settings = _engine(request).settings()
    try:
        return await quark.list_share(
            payload.url,
            payload.passcode or None,
            payload.pdir_fid or "0",
            proxy=_proxy(settings),
        )
    except QuarkError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/download")
async def quark_download(request: Request, payload: QuarkDownloadRequest) -> dict[str, Any]:
    engine = _engine(request)
    settings = engine.settings()
    proxy = _proxy(settings)
    directory = _resolve_directory(payload.directory, engine)
    cookie, _source, cookie_error = await quark.effective_cookie(settings)
    if not cookie:
        detail = "需要先登录夸克网盘：请在「偏好设置 → 夸克网盘」点击「一键登录夸克」扫码，或在「浏览器 Cookie」中启用已登录的浏览器"
        if cookie_error:
            detail = f"未能复用浏览器登录态：{cookie_error}；也可以点击「一键登录夸克」扫码"
        raise HTTPException(status_code=400, detail=detail)
    selections = [item.model_dump() for item in payload.items]
    try:
        expanded = await quark.expand_selection(
            payload.url, payload.passcode or None, selections, proxy=proxy
        )
    except QuarkError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    errors: list[str] = list(expanded.get("errors") or [])
    if not expanded["files"]:
        detail = "没有找到可下载的文件"
        if errors:
            detail += "：" + "；".join(errors[:3])
        raise HTTPException(status_code=400, detail=detail)
    try:
        resolved = await quark.resolve_files(
            cookie, payload.url, payload.passcode or None, expanded["files"], proxy=proxy
        )
    except QuarkError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    errors.extend(resolved.get("errors") or [])
    # 会话 Cookie（__puus 等）可能在转存/取直链过程中被夸克刷新，写回以便后续继续使用
    refreshed_cookie = resolved.get("cookie")
    if refreshed_cookie and quark._normalize_cookie(refreshed_cookie) != quark._normalize_cookie(cookie):
        _save_cookie(engine, refreshed_cookie)

    # 夸克 CDN 按连接限速，默认给到 16 连接；用户可继续在 1~32 内调整
    conn = max(1, min(int(payload.connections or 16), 32))
    created: list[dict[str, Any]] = []
    for item in resolved["files"]:
        filename = sanitize_filename(str(item.get("name") or "quark_file"))
        size = int(item.get("size") or 0)
        record = engine.repo.create(
            {
                "url": item["url"],
                "mirrors": [],
                "filename": filename,
                "directory": str(directory),
                "total": size,
                "connections": conn,
                "headers": {
                    "User-Agent": quark._UA,
                    "Referer": "https://pan.quark.cn/",
                    "Cookie": cookie,
                },
                "checksum_type": None,
                "checksum": None,
                "etag": None,
                "last_modified": None,
                "content_type": None,
                "ranges": True,
                "kind": "http",
                "meta": {"source": "quark", "share_fid": str(item.get("fid") or "")},
                "status": "queued" if payload.start else "paused",
            }
        )
        task = engine.create(record, autostart=payload.start)
        created.append(task.snapshot())
    if created:
        engine._broadcast(engine.snapshot())  # noqa: SLF001
    message = f"已加入 {len(created)} 个下载任务" if created else "未创建下载任务"
    return {
        "ok": bool(created),
        "created": created,
        "total": len(created),
        "errors": errors[:20],
        "message": message,
    }
