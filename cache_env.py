"""把本项目的开发/构建缓存统一放到 D 盘。

用法：
    from cache_env import configure
    configure()
可用 FERRY_CACHE_ROOT 覆盖默认目录。
"""
from __future__ import annotations

import os
from pathlib import Path

DEFAULT_ROOT = Path(r"D:\FerryCache")


def configure(root: str | Path | None = None) -> Path:
    base = Path(root or os.environ.get("FERRY_CACHE_ROOT") or DEFAULT_ROOT)
    mapping = {
        "PIP_CACHE_DIR": base / "pip",
        "npm_config_cache": base / "npm",
        "PLAYWRIGHT_BROWSERS_PATH": base / "playwright",
        "PYINSTALLER_CONFIG_DIR": base / "pyinstaller",
    }
    for folder in (*mapping.values(), base / "temp"):
        folder.mkdir(parents=True, exist_ok=True)
    for key, folder in mapping.items():
        os.environ.setdefault(key, str(folder))
    # 只影响当前构建/测试进程及其子进程，不改系统级 TEMP
    os.environ["TEMP"] = str(base / "temp")
    os.environ["TMP"] = str(base / "temp")
    os.environ.setdefault("FERRY_CACHE_ROOT", str(base))
    return base
