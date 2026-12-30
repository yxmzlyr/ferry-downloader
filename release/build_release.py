"""按版本发布 Ferry：产出版本化 zip / Setup exe，并累积 manifest.json 历史。

用法：
    .venv\\Scripts\\python.exe release\\build_release.py --version 2.2.0 --notes "更新说明"
    .venv\\Scripts\\python.exe release\\build_release.py --version 2.2.0 --notes "..." --base-url https://host/ferry

产出（release\\ 目录）：
    ferry-<version>.zip        版本化更新包
    Ferry-Setup-<version>.exe  版本化安装包
    manifest.json              累积历史版本的更新源清单
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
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
RELEASE = ROOT / "release"
DOC = ROOT / "更新源说明.md"
INDEX_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>Ferry 更新源</title>
<style>
  body { margin: 0; background: #efece4; color: #17181a;
         font: 14px/1.7 "Segoe UI", "Microsoft YaHei", sans-serif; }
  .wrap { max-width: 720px; margin: 0 auto; padding: 48px 24px 64px; }
  h1 { font-size: 22px; letter-spacing: 0.02em; margin: 0 0 4px; }
  .sub { color: #7a7974; font-size: 12px; letter-spacing: 0.14em;
         text-transform: uppercase; margin-bottom: 28px; }
  section { background: #fffdf7; border: 1px solid rgba(23,24,26,0.13);
            border-radius: 12px; padding: 18px 20px; margin-bottom: 14px; }
  h2 { font-size: 13px; margin: 0 0 10px; letter-spacing: 0.08em; color: #7a7974; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  td { padding: 7px 0; border-bottom: 1px solid rgba(23,24,26,0.07); }
  td:last-child { text-align: right; }
  a { color: #2440d2; text-decoration: none; }
  code { background: rgba(23,24,26,0.06); padding: 1px 6px; border-radius: 5px;
         font-size: 12px; }
  .note { color: #7a7974; font-size: 12px; margin: 10px 0 0; }
</style>
</head>
<body>
<div class="wrap">
  <h1>Ferry 更新源</h1>
  <p class="sub">SEGMENTED TRANSFER / RELEASE CHANNEL</p>

  <section>
    <h2>在软件里使用</h2>
    <p>设置 → 软件更新 → 更新源，填入：</p>
    <p><code id="src">…/manifest.json</code></p>
    <p class="note">或把下载的 manifest.json 重命名为 update-source.json 放进 D://Ferry数据。</p>
  </section>

  <section>
    <h2>版本列表</h2>
    <table>
<!--VERSIONS-->
    </table>
    <p class="note">每次发布由 release/build_release.py 产出新版本 zip，历史版本保留可回退。</p>
  </section>
</div>
<script>document.getElementById("src").textContent = location.href.replace(/[^/]*$/, "manifest.json");</script>
</body>
</html>
"""


def set_version(version: str) -> None:
    config = ROOT / "server" / "app" / "config.py"
    text = config.read_text("utf-8")
    text = re.sub(r'APP_VERSION = "[^"]+"', f'APP_VERSION = "{version}"', text)
    config.write_text(text, "utf-8")
    print("APP_VERSION →", version)


def build_app(skip_build: bool = False) -> None:
    if not skip_build:
        # 版本号已写入 config，必须由这次构建打进 exe——否则 zip 里是旧版本
        pyi = ROOT / ".venv" / "Scripts" / "pyinstaller.exe"
        subprocess.run(
            [
                str(pyi), "--noconfirm", "--clean", "--windowed", "--name", "Ferry",
                "--icon", str(ROOT / "app.ico"),
                "--add-data", f"{ROOT / 'web' / 'dist'};web/dist",
                "--paths", str(ROOT / "server"),
                "--collect-all", "webview", "--collect-all", "clr_loader", "--collect-all", "libtorrent",
                "--collect-all", "yt_dlp", "--collect-all", "imageio_ffmpeg",
                "--collect-all", "playwright", "--collect-all", "greenlet",
                "--hidden-import", "uvicorn.logging", "--hidden-import", "uvicorn.loops.auto",
                "--hidden-import", "uvicorn.protocols.http.auto", "--hidden-import", "uvicorn.protocols.http.h11_impl",
                "--hidden-import", "uvicorn.protocols.websockets.auto", "--hidden-import", "uvicorn.lifespan.on",
                "--hidden-import", "pythonnet", "--hidden-import", "segno", "--hidden-import", "socksio",
                "--hidden-import", "app.main",
                str(ROOT / "desktop.py"),
            ],
            check=True, cwd=str(ROOT),
        )
    if not APP_DIR.exists():
        sys.exit(f"缺少主程序目录：{APP_DIR}")
    # 说明文档随包分发
    if DOC.exists():
        shutil.copyfile(DOC, APP_DIR / DOC.name)


def make_zip(version: str) -> tuple[Path, str, int]:
    RELEASE.mkdir(parents=True, exist_ok=True)
    out = RELEASE / f"ferry-{version}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for item in APP_DIR.rglob("*"):
            if item.is_file():
                archive.write(item, item.relative_to(APP_DIR).as_posix())
    data = out.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    print("payload:", out.name, len(data) // 1024, "KB  sha256:", digest[:16], "…")
    return out, digest, len(data)


def make_setup(version: str) -> Path:
    subprocess.run(
        [str(ROOT / ".venv" / "Scripts" / "python.exe"), str(ROOT / "installer" / "build_installer.py")],
        check=True, cwd=str(ROOT),
    )
    src = DIST / "Ferry-Setup.exe"
    out = RELEASE / f"Ferry-Setup-{version}.exe"
    shutil.copyfile(src, out)
    print("installer:", out.name, out.stat().st_size // 1024, "KB")
    return out


def update_manifest(version: str, url: str, sha256: str, size: int, notes: str) -> Path:
    path = RELEASE / "manifest.json"
    manifest: dict = {}
    if path.exists():
        try:
            manifest = json.loads(path.read_text("utf-8"))
        except json.JSONDecodeError:
            manifest = {}

    rows = [r for r in manifest.get("versions", []) if r.get("version") != version]
    rows.insert(0, {
        "version": version, "url": url, "sha256": sha256,
        "notes": notes, "size": size,
    })

    def key(row: dict) -> tuple:
        try:
            return tuple(int(p) for p in str(row["version"]).split("."))
        except ValueError:
            return (0,)

    rows.sort(key=key, reverse=True)
    top = rows[0]
    manifest = {
        "version": top["version"], "url": top["url"], "sha256": top["sha256"],
        "notes": top["notes"], "size": top["size"], "versions": rows,
    }
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8")
    if DOC.exists():
        shutil.copyfile(DOC, RELEASE / DOC.name)
    update_index(rows)
    print("manifest:", path, "版本数:", len(rows))
    return path


def update_index(rows: list[dict]) -> None:
    """生成发布页版本表，避免新增版本后静态页仍停留在旧版本。"""
    body = []
    for row in rows:
        label = "最新版" if row is rows[0] else ("当前稳定版" if row["version"] == "2.2.0" else "历史版本")
        body.append(
            f'      <tr><td><a href="{row["url"]}">{row["url"]}</a>'
            f' · {row["version"]}</td><td>{label}</td></tr>'
        )
    body.append('      <tr><td><a href="manifest.json">manifest.json</a></td><td>更新清单</td></tr>')
    body.append('      <tr><td><a href="更新源说明.md">更新源说明.md</a></td><td>文档</td></tr>')
    html = INDEX_TEMPLATE.replace("<!--VERSIONS-->", "\n".join(body))
    (RELEASE / "index.html").write_text(html, "utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="按版本发布 Ferry")
    parser.add_argument("--version", required=True, help="例如 2.2.0")
    parser.add_argument("--notes", default="", help="更新说明")
    parser.add_argument("--base-url", default="", help="清单里 zip 的公网前缀，例如 https://host/ferry")
    parser.add_argument("--skip-setup", action="store_true", help="只出 zip，不重新构建安装器")
    parser.add_argument("--skip-app-build", action="store_true", help="不重新构建 Ferry.exe（仅当已构建过）")
    args = parser.parse_args()
    version = args.version.strip()

    set_version(version)
    build_app(skip_build=args.skip_app_build)
    # 安装器 / 更新包凭这个文件写系统里的显示版本
    (APP_DIR / "version.txt").write_text(version, encoding="utf-8")
    zip_path, digest, size = make_zip(version)
    if not args.skip_setup:
        make_setup(version)
    url = f"{args.base_url.rstrip('/')}/ferry-{version}.zip" if args.base_url else zip_path.name  # 默认相对：清单搬到哪个域名都能用
    update_manifest(version, url, digest, size, args.notes)
    print("完成。把 release\\ 目录传到静态空间，把 manifest.json 地址填进软件即可。")


if __name__ == "__main__":
    main()
