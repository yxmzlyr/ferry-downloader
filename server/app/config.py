"""运行路径与默认配置。所有可变配置都落在 SQLite 的 settings 表里。

打包成 exe 后：
- 只读资源（前端产物）位于 PyInstaller 解包目录；
- 优先沿用已有数据库。首次安装选择可写的数据盘或 %LOCALAPPDATA%。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))


def _resource_root() -> Path:
    if FROZEN:
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parents[2]


def _drive_roots() -> list[Path]:
    roots = []
    for drive in ("D:/", "E:/", "F:/", "G:/"):
        root = Path(drive)
        try:
            if root.is_absolute() and root.is_dir():
                roots.append(root)
        except OSError:
            continue
    return roots


def prepare_directory(directory: Path) -> None:
    """通过实际创建、写入和关闭临时文件确认权限及磁盘空间。"""
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory, prefix=".ferry-check-") as probe:
        probe.write(b"1")


def _first_writable(candidates: list[Path]) -> Path | None:
    for directory in candidates:
        try:
            prepare_directory(directory)
            return directory
        except (OSError, ValueError):
            continue
    return None


def _data_root() -> Path:
    override = os.environ.get("FERRY_DATA_DIR") or os.environ.get("DUOCHENG_DATA_DIR")
    if override:
        return Path(override)
    if not FROZEN:
        return _resource_root() / "data"
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    candidates = [root / "Ferry数据" for root in _drive_roots()] + [Path(base) / "Ferry数据"]
    # 已有数据库即使临时只读、被占用，也不能悄悄改用空库。
    for directory in candidates:
        try:
            if (directory / "duocheng.db").is_file():
                return directory
        except PermissionError:
            return directory
        except OSError:
            continue
    return _first_writable(candidates) or candidates[-1]


ROOT = _resource_root()
WEB_DIST = ROOT / "web" / "dist"

DATA_DIR = _data_root()
TASK_WORKSPACE = DATA_DIR / "tasks"
DB_PATH = DATA_DIR / "duocheng.db"

APP_NAME = "Ferry"
APP_VERSION = "3.0.6"

def _download_candidates() -> list[Path]:
    return [root / "Ferry下载" for root in _drive_roots()] + [Path.home() / "Downloads" / "Ferry下载"]


def writable_download_dir() -> Path | None:
    return _first_writable(_download_candidates())


DEFAULT_DOWNLOAD_DIR = _download_candidates()[0]
LEGACY_DOWNLOAD_DIR = Path.home() / "Downloads" / "多程下载"  # 旧默认，启动时迁移

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 设置项：键 -> 默认值。速率单位均为 KB/s，0 表示不限速。
DEFAULT_SETTINGS: dict[str, object] = {
    "download_dir": str(DEFAULT_DOWNLOAD_DIR),
    "max_concurrent_tasks": 3,
    "connections": 8,
    "global_speed_limit": 0,
    "task_speed_limit": 0,
    "checksum_type": "sha256",
    "user_agent": DEFAULT_USER_AGENT,
    # 视频页面下载时复用浏览器登录态 Cookie（空 = 关闭）。可选 edge/chrome/firefox 等，
    # 用于解锁需要登录的站点（如 B 站大会员 1080P 高码率）。
    "cookie_browser": "",
    # 可选 Netscape 格式 cookies.txt 文件路径（空 = 关闭）。
    "cookie_file": "",
    # 夸克网盘登录 Cookie（可选，用于在偏好设置填入后直接解析并下载 pan.quark.cn 分享链接）。
    "quark_cookie": "",
    # YouTube 优先免登录多客户端模式（公开视频无需登录；仅在年龄/会员受限时回退 Cookie）。
    "youtube_guest": True,
    # 代理地址（空 = 关闭）。用于访问境外视频平台（YouTube / X / Instagram 等），
    # 格式 http://127.0.0.1:7890 或 socks5://127.0.0.1:1080。作用于 yt-dlp 提取/下载
    # 与直链下载；保存后即时热生效。
    "proxy": "",
    "open_folder_when_done": False,
    "auto_start": True,
    "bt_port": 6881,
    "bt_upload_limit": 500,
    "update_source": "https://raw.githubusercontent.com/yxmzlyr/ferry-downloader/main/release/manifest.json",
    "ui_theme": "obsidian",
    "ui_layout": "bento",
}

LEGACY_UPDATE_HOSTS = ("wbapp-3nrjv5mjdqopscyjlttuvj.app.workbuddy.host",)

# 分段下载的最小切片，低于该体积的切片收益低于开销
MIN_SEGMENT_SIZE = 512 * 1024
MAX_CONNECTIONS = 32


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    TASK_WORKSPACE.mkdir(parents=True, exist_ok=True)
