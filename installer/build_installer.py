"""构建 Ferry-Setup.exe：把主程序打包结果压成 payload，再封进单文件安装器。"""
from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cache_env import configure as configure_cache  # noqa: E402

configure_cache()

DIST = ROOT / "dist"
APP_DIR = DIST / "Ferry"
PAYLOAD = Path(__file__).parent / "ferry-app.zip"


def zip_app() -> None:
    if not APP_DIR.exists():
        sys.exit(f"缺少主程序目录：{APP_DIR}，请先打包主程序")
    doc = ROOT / "更新源说明.md"
    if doc.exists():
        import shutil
        shutil.copyfile(doc, APP_DIR / doc.name)
    PAYLOAD.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(PAYLOAD, "w", zipfile.ZIP_DEFLATED) as archive:
        for item in APP_DIR.rglob("*"):
            if item.is_file():
                archive.write(item, item.relative_to(APP_DIR).as_posix())
    print("payload:", PAYLOAD.stat().st_size // 1024, "KB")


def build_setup() -> None:
    pyi = ROOT / ".venv" / "Scripts" / "pyinstaller.exe"
    subprocess.run(
        [
            str(pyi), "--noconfirm", "--clean", "--onefile", "--windowed",
            "--name", "Ferry-Setup", "--icon", str(ROOT / "app.ico"),
            "--add-data", f"{PAYLOAD};.",
            str(Path(__file__).parent / "setup_main.py"),
        ],
        check=True,
        cwd=str(ROOT),
    )
    out = DIST / "Ferry-Setup.exe"
    print("installer:", out, out.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    zip_app()
    build_setup()
