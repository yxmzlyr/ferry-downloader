"""不重新打包，直接验证 updater.apply 在中文路径下的 PowerShell 脚本。"""
from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(r"D:\多程下载器")
sys.path.insert(0, str(ROOT / "server"))
from app.core import updater

BASE = Path(r"D:\DeepSeek\软件测试和完善\testdata") / "中文路径测试"
INSTALL = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Ferry"
if BASE.exists():
    shutil.rmtree(BASE, ignore_errors=True)
APP = BASE / "程序"
DATA = BASE / "数据"
STAGE = BASE / "更新包"
PAYLOAD = STAGE / "payload"
APP.mkdir(parents=True)
DATA.mkdir(parents=True)
PAYLOAD.mkdir(parents=True)
shutil.copytree(INSTALL, APP, dirs_exist_ok=True)
shutil.copyfile(APP / "Ferry.exe", PAYLOAD / "Ferry.exe")
(PAYLOAD / "version.txt").write_text("9.9.9", encoding="utf-8")
(PAYLOAD / "applied.marker").write_text("unicode-apply-ok", encoding="utf-8")

os.environ["FERRY_DATA_DIR"] = str(DATA)
updater.STAGING = STAGE
updater.STATE.update(stage="ready", sha256=None)
sys.frozen = True
sys.executable = str(APP / "Ferry.exe")
print("payload:", PAYLOAD, flush=True)
result = updater.apply()
print("apply result:", result["stage"], flush=True)
print("script:", STAGE / "apply.ps1", flush=True)
