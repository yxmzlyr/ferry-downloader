"""API 出入参模型。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

Status = Literal[
    "queued", "probing", "downloading", "paused", "merging", "done", "error", "cancelled"
]


class TaskCreate(BaseModel):
    url: str
    mirrors: list[str] = Field(default_factory=list)
    filename: str | None = None
    directory: str | None = None
    connections: int | None = Field(default=None, ge=1, le=32)
    headers: dict[str, str] = Field(default_factory=dict)
    checksum_type: str | None = None
    checksum: str | None = None
    quality: str | None = None
    start: bool = True

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        value = value.strip()
        if not value.lower().startswith(("http://", "https://", "magnet:?")):
            raise ValueError("仅支持 http / https / 磁力链接")
        return value

    @field_validator("mirrors")
    @classmethod
    def _check_mirrors(cls, values: list[str]) -> list[str]:
        cleaned = []
        for item in values:
            item = item.strip()
            if item and item.lower().startswith(("http://", "https://")):
                cleaned.append(item)
        return cleaned


class ProbeRequest(BaseModel):
    url: str
    mirrors: list[str] = Field(default_factory=list)
    headers: dict[str, str] = Field(default_factory=dict)


class TaskPatch(BaseModel):
    speed_limit: int | None = Field(default=None, ge=0)
    reset_speed_limit: bool = False
    connections: int | None = Field(default=None, ge=1, le=32)


class MirrorReport(BaseModel):
    url: str
    ok: bool
    total: int = 0
    ranges: bool = False
    speed: int = 0
    error: str | None = None


class ProbeResult(BaseModel):
    url: str
    filename: str
    total: int
    ranges: bool
    content_type: str | None = None
    etag: str | None = None
    last_modified: str | None = None
    suggested_connections: int
    mirrors: list[MirrorReport] = Field(default_factory=list)


class TaskOut(BaseModel):
    id: str
    url: str
    mirrors: list[str]
    filename: str
    directory: str
    total: int
    downloaded: int
    status: str
    connections: int
    speed: int
    eta: int | None
    error: str | None
    checksum_type: str | None
    created_at: float
    segments: list[dict[str, Any]] = Field(default_factory=list)
    path: str | None = None


class SettingsOut(BaseModel):
    download_dir: str
    max_concurrent_tasks: int
    connections: int
    global_speed_limit: int
    task_speed_limit: int
    checksum_type: str
    user_agent: str
    open_folder_when_done: bool
    auto_start: bool
    bt_port: int
    bt_upload_limit: int
    update_source: str
    proxy: str = ""
    cookie_browser: str = ""
    cookie_file: str = ""
    youtube_guest: bool = True
    ui_theme: str = "arc"
    ui_layout: str = "bento"


class SettingsPatch(BaseModel):
    download_dir: str | None = None
    max_concurrent_tasks: int | None = Field(default=None, ge=1, le=10)
    connections: int | None = Field(default=None, ge=1, le=32)
    global_speed_limit: int | None = Field(default=None, ge=0)
    task_speed_limit: int | None = Field(default=None, ge=0)
    checksum_type: str | None = None
    user_agent: str | None = None
    open_folder_when_done: bool | None = None
    auto_start: bool | None = None
    bt_port: int | None = Field(default=None, ge=1024, le=65535)
    bt_upload_limit: int | None = Field(default=None, ge=0)
    update_source: str | None = None
    proxy: str | None = None
    cookie_browser: str | None = None
    cookie_file: str | None = None
    youtube_guest: bool | None = None
    ui_theme: str | None = None
    ui_layout: str | None = None
