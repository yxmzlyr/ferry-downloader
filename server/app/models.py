"""API 出入参模型。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Status = Literal[
    "queued", "probing", "downloading", "paused", "merging", "done", "error", "cancelled"
]


class TaskCreate(BaseModel):
    model_config = ConfigDict(str_max_length=8192)

    url: str = Field(max_length=8192)
    mirrors: list[str] = Field(default_factory=list, max_length=8)
    filename: str | None = Field(default=None, max_length=240)
    directory: str | None = Field(default=None, max_length=4096)
    connections: int | None = Field(default=None, ge=1, le=32)
    headers: dict[str, str] = Field(default_factory=dict, max_length=32)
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

    @field_validator("headers")
    @classmethod
    def _check_headers(cls, values: dict[str, str]) -> dict[str, str]:
        for key, value in values.items():
            if not key or len(key) > 128 or len(value) > 8192 or "\r" in key + value or "\n" in key + value:
                raise ValueError("请求头字段无效或过长")
        return values


class ProbeRequest(BaseModel):
    url: str = Field(max_length=8192)
    mirrors: list[str] = Field(default_factory=list, max_length=8)
    headers: dict[str, str] = Field(default_factory=dict, max_length=32)

    @field_validator("headers")
    @classmethod
    def _check_headers(cls, values: dict[str, str]) -> dict[str, str]:
        for key, value in values.items():
            if not key or len(key) > 128 or len(value) > 8192 or "\r" in key + value or "\n" in key + value:
                raise ValueError("请求头字段无效或过长")
        return values


class QuarkListRequest(BaseModel):
    url: str = Field(max_length=8192)
    passcode: str = Field(default="", max_length=64)
    pdir_fid: str = Field(default="0", max_length=128)


class QuarkSelection(BaseModel):
    fid: str = Field(max_length=128)
    parent_fid: str = Field(default="0", max_length=128)
    is_dir: bool = False


class QuarkDownloadRequest(BaseModel):
    url: str = Field(max_length=8192)
    passcode: str = Field(default="", max_length=64)
    items: list[QuarkSelection] = Field(min_length=1, max_length=10000)
    directory: str | None = Field(default=None, max_length=4096)
    connections: int | None = Field(default=None, ge=1, le=32)
    start: bool = True


class QuarkImportRequest(BaseModel):
    browser: str = Field(default="", max_length=64)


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
    quark_cookie: str = ""
    youtube_guest: bool = True
    ui_theme: str = "obsidian"
    ui_layout: str = "bento"


class SettingsPatch(BaseModel):
    download_dir: str | None = Field(default=None, max_length=4096)
    max_concurrent_tasks: int | None = Field(default=None, ge=1, le=10)
    connections: int | None = Field(default=None, ge=1, le=32)
    global_speed_limit: int | None = Field(default=None, ge=0)
    task_speed_limit: int | None = Field(default=None, ge=0)
    checksum_type: str | None = None
    user_agent: str | None = Field(default=None, max_length=1024)
    open_folder_when_done: bool | None = None
    auto_start: bool | None = None
    bt_port: int | None = Field(default=None, ge=1024, le=65535)
    bt_upload_limit: int | None = Field(default=None, ge=0)
    update_source: str | None = Field(default=None, max_length=8192)
    proxy: str | None = Field(default=None, max_length=2048)
    cookie_browser: str | None = Field(default=None, max_length=64)
    cookie_file: str | None = Field(default=None, max_length=4096)
    quark_cookie: str | None = Field(default=None, max_length=8192)
    youtube_guest: bool | None = None
    ui_theme: str | None = Field(default=None, max_length=64)
    ui_layout: str | None = Field(default=None, max_length=64)

    @field_validator("*")
    @classmethod
    def _check_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            if "\x00" in value:
                raise ValueError("设置包含无效字符")
            value.encode("utf-8")
        return value

    @field_validator("download_dir")
    @classmethod
    def _check_download_dir(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("下载目录不能为空")
        return value


class SubscriptionCreate(BaseModel):
    model_config = ConfigDict(str_max_length=8192)

    name: str = Field(default="未命名订阅", max_length=120)
    url: str = Field(max_length=8192)
    directory: str | None = Field(default=None, max_length=4096)
    keywords: str = Field(default="", max_length=2000)
    interval_min: int = Field(default=30, ge=5, le=10080)
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def _check_http_url(cls, value: str) -> str:
        value = value.strip()
        if not value.lower().startswith(("http://", "https://")):
            raise ValueError("请填写 http/https 订阅地址")
        return value


class SubscriptionPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    url: str | None = Field(default=None, max_length=8192)
    directory: str | None = Field(default=None, max_length=4096)
    keywords: str | None = Field(default=None, max_length=2000)
    interval_min: int | None = Field(default=None, ge=5, le=10080)
    enabled: bool | None = None

    @field_validator("url")
    @classmethod
    def _check_http_url(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if not value.lower().startswith(("http://", "https://")):
            raise ValueError("订阅地址必须是 http/https")
        return value
