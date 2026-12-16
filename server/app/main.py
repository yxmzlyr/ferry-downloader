"""应用装配：生命周期、本地安全守卫、静态资源托管。"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import quark as quark_api
from .api import settings as settings_api
from .api import subscriptions as subscriptions_api
from .api import system as system_api
from .api import tasks as tasks_api
from .api import update as update_api
from .config import (
    APP_NAME,
    APP_VERSION,
    DEFAULT_DOWNLOAD_DIR,
    LEGACY_DOWNLOAD_DIR,
    WEB_DIST,
    ensure_dirs,
)
from .core.engine import Engine
from .store.db import Database
from .store.repo import SettingsRepo, SubscriptionRepo, TaskRepo

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_dirs()
    database = Database()
    engine = Engine(
        TaskRepo(database), SettingsRepo(database), SubscriptionRepo(database)
    )
    # 旧版默认下载目录在 C 盘，迁到 D://Ferry下载
    saved_dir = engine.settings().get("download_dir")
    if saved_dir and str(Path(saved_dir).resolve()) == str(LEGACY_DOWNLOAD_DIR.resolve()):
        engine.settings_repo.patch({"download_dir": str(DEFAULT_DOWNLOAD_DIR)})
    await engine.start()
    app.state.engine = engine
    try:
        yield
    finally:
        await engine.stop()
        database.close()


def create_app() -> FastAPI:
    app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def local_guard(request: Request, call_next):
        """只接受本机前端发起的写请求：跨站表单无法伪造自定义头。"""
        if request.method in WRITE_METHODS and request.url.path.startswith("/api/"):
            if request.headers.get("x-duocheng-client") != "1":
                return JSONResponse({"detail": "缺少客户端标识"}, status_code=403)
            if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
                return JSONResponse({"detail": "拒绝跨站本地请求"}, status_code=403)
            origin = request.headers.get("origin")
            if origin and origin != "null":
                try:
                    parsed = urlsplit(origin)
                    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {
                        "localhost", "127.0.0.1", "::1"
                    }:
                        return JSONResponse({"detail": "请求来源不是本机应用"}, status_code=403)
                except ValueError:
                    return JSONResponse({"detail": "请求来源无效"}, status_code=403)
        response = await call_next(request)
        # 启动页来自 about:blank（origin=null），只有这个探针需要允许跨源读取。
        # 它不带任何数据，仅回答「服务起来了没」。
        if request.url.path == "/api/system/ping":
            response.headers["Access-Control-Allow-Origin"] = "*"
            response.headers["Cache-Control"] = "no-store"
        return response

    app.include_router(tasks_api.router)
    app.include_router(settings_api.router)
    app.include_router(system_api.router)
    app.include_router(subscriptions_api.router)
    app.include_router(update_api.router)
    app.include_router(quark_api.router)

    if WEB_DIST.exists():
        app.mount("/", StaticFiles(directory=WEB_DIST, html=True), name="web")
    else:

        @app.get("/", response_class=HTMLResponse)
        async def placeholder() -> str:
            return (
                "<html><body style='font-family:system-ui;padding:48px;color:#334'>"
                "<h3>前端资源尚未构建</h3><p>请在 web 目录执行 <code>npm install && npm run build</code>。</p>"
                "</body></html>"
            )

    return app


app = create_app()
