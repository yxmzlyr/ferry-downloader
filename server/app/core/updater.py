"""自更新：检查清单 → 选版本 → 下载校验 → 暂存 → 由 cmd 完成替换并重启。

清单格式 v2（任意 HTTP 地址、file:// 地址或本地 json 路径）：
{
  "version": "2.2.0",                  // 最新版（供自动检查比较）
  "url": "https://.../ferry-2.2.0.zip",
  "sha256": "...", "notes": "...", "size": 123,
  "versions": [                        // 可选：历史版本表，供挑选与回退测试
    {"version": "2.2.0", "url": "...", "sha256": "...", "notes": "...", "size": 123},
    {"version": "2.1.0", "url": "...", "sha256": "...", "notes": "...", "size": 123}
  ]
}
v1（只有顶层四个字段）同样兼容。
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse, urlunparse

import httpx

from ..config import APP_VERSION, DATA_DIR
from .url_policy import validate_public_http_url

STAGING = DATA_DIR / "update"
FIELDS = (
    "stage", "progress", "latest", "notes", "error", "size", "url",
    "versions", "target", "source", "sha256",
)

# 网关层错误码 → 人话。502/503/504 由负载均衡给出，通常意味着后端没起或正在重启
GATEWAY_ERRORS = {
    502: "网关 502：更新服务后端不可用（多为实例重启或停机）",
    503: "网关 503：更新服务暂时不可用",
    504: "网关 504：更新服务响应超时",
}
RETRY_STATUS = {502, 503, 504}
# 下载/检查都可能踩到的瞬时故障：超时、连接重置、DNS 抖动
RETRY_ERRORS = (httpx.TimeoutException, httpx.TransportError)
MAX_UPDATE_BYTES = 512 * 1024 * 1024
_RAW_GH_RE = re.compile(r"^https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+)$")


def _manifest_candidates(source: str) -> list[str]:
    """GitHub raw 清单自动附加国内直连镜像，不开代理也能检查更新。"""
    m = _RAW_GH_RE.match(source.strip())
    if not m:
        return [source]
    owner, repo, branch, path = m.groups()
    return [
        f"https://gh-proxy.com/{source}",
        f"https://hk.gh-proxy.com/{source}",
        f"https://gh-proxy.org/{source}",
        source,
        f"https://fastly.jsdelivr.net/gh/{owner}/{repo}@{branch}/{path}",
        f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{branch}/{path}",
    ]


def _release_candidates(url: str) -> list[str]:
    """GitHub Releases 更新包自动附加国内加速节点，支持跨镜像断点续传。"""
    clean = url.strip()
    if clean.startswith("https://github.com/"):
        return [
            f"https://hk.gh-proxy.com/{clean}",
            f"https://gh-proxy.com/{clean}",
            f"https://gh-proxy.org/{clean}",
            clean,
        ]
    return [clean]


@asynccontextmanager
async def _public_stream(client: httpx.AsyncClient, url: str, **kwargs):
    """Stream an update URL while validating each redirect destination."""
    current = await validate_public_http_url(url)
    for hop in range(6):
        await validate_public_http_url(current)
        async with client.stream("GET", current, follow_redirects=False, **kwargs) as response:
            if getattr(response, "is_redirect", False):
                location = response.headers.get("location")
                if not location or hop == 5:
                    raise ValueError("更新包重定向次数过多或目标无效")
                current = urljoin(current, location)
                continue
            yield response
            return
    raise ValueError("更新包重定向次数过多")

STATE: dict[str, Any] = {
    "stage": "idle", "progress": 0, "latest": None,
    "notes": None, "error": None, "size": 0, "url": None,
    "versions": [], "target": None, "source": None, "sha256": None,
}
# 下载开始时快照，避免用户中途改选版本导致校验对错包
_PENDING_SHA: dict[str, Any] = {"sha256": None, "version": None}
# 进度类阶段不允许被「检查」覆盖
BUSY_STAGES = ("downloading", "applying")


def status() -> dict[str, Any]:
    payload = {key: STATE.get(key) for key in FIELDS}
    payload["current"] = APP_VERSION
    payload["frozen"] = bool(getattr(sys, "frozen", False))
    return payload


def _reset(**fields: Any) -> None:
    STATE.update(stage="idle", progress=0, latest=None, notes=None,
                 error=None, size=0, url=None, versions=[], target=None)
    STATE.update(fields)


def _version_key(text: str) -> tuple[int, ...]:
    numbers = re.findall(r"\d+", str(text or ""))
    return tuple(int(item) for item in numbers) or (0,)


def _newer(latest: str, current: str) -> bool:
    """按数字段比较版本，容忍 2.2 / 2.2.0 / v2.3.0 等写法。"""
    try:
        left, right = _version_key(latest), _version_key(current)
        width = max(len(left), len(right))
        return left + (0,) * (width - len(left)) > right + (0,) * (width - len(right))
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------- 读取清单
def _local_path(source: str) -> Path | None:
    """file:// 或裸路径 → 本地 Path；HTTP 源返回 None。"""
    text = (source or "").strip().strip('"')
    if not text or text.startswith(("http://", "https://")):
        return None
    if text.startswith("file://"):
        raw = unquote(text[7:])
        if raw.lower().startswith("localhost/"):
            raw = raw[10:]
        if raw.startswith("/") and len(raw) > 2 and raw[2] == ":":
            raw = raw[1:]  # /C:/... → C:/...
        return Path(raw)
    return Path(text)


async def _get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    *,
    timeout: float = 10.0,
    attempts: int = 2,
) -> httpx.Response:
    """5xx / 超时重试，指数退避；4xx 直接返回（重试也没用）。"""
    delay = 0.5
    last_error: Exception | None = None
    for index in range(attempts):
        try:
            current = await validate_public_http_url(url)
            for hop in range(6):
                await validate_public_http_url(current)
                async with client.stream("GET", current, timeout=timeout, follow_redirects=False) as streamed:
                    if streamed.is_redirect:
                        location = streamed.headers.get("location")
                        if not location or hop == 5:
                            raise ValueError("更新清单重定向次数过多或目标无效")
                        current = urljoin(current, location)
                        continue
                    declared = int(streamed.headers.get("content-length") or 0)
                    if declared > 2 * 1024 * 1024:
                        raise ValueError("更新清单超过 2 MB 限制")
                    body = bytearray()
                    async for chunk in streamed.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > 2 * 1024 * 1024:
                            raise ValueError("更新清单超过 2 MB 限制")
                    clean_headers = [
                        (k, v) for k, v in streamed.headers.raw
                        if k.lower() != b"content-encoding"
                    ]
                    response = httpx.Response(
                        streamed.status_code, headers=clean_headers, content=bytes(body),
                        request=streamed.request,
                    )
                    break
            if response.status_code not in RETRY_STATUS or index == attempts - 1:
                return response
        except RETRY_ERRORS as exc:
            last_error = exc
            if index == attempts - 1:
                raise
        await asyncio.sleep(delay)
        delay *= 3
    if last_error:
        raise last_error
    return response  # type: ignore[name-defined]


def _status_error(response: httpx.Response) -> str:
    """把 HTTP 状态码翻译成能指导下一步动作的中文。"""
    code = response.status_code
    if code in GATEWAY_ERRORS:
        return GATEWAY_ERRORS[code]
    if code in (401, 403):
        return (
            f"HTTP {code}：更新源拒绝访问。多半是 sharecode 缺失/过期，"
            "请把完整链接（含 ?sharecode=…）重新填进更新源"
        )
    if code == 404:
        return "HTTP 404：更新源不存在，请确认 manifest 地址或文件名没写错"
    if code >= 500:
        return f"HTTP {code}：更新服务内部错误，稍后重试"
    return f"更新源返回 HTTP {code}"


async def _fetch_manifest(source: str, client: httpx.AsyncClient | None) -> dict[str, Any]:
    local = _local_path(source)
    if local is not None:
        if not local.exists():
            raise FileNotFoundError(f"清单文件不存在：{local}")
        return json.loads(local.read_text("utf-8"))
    assert client is not None
    candidates = _manifest_candidates(source)
    per_timeout = 6.0 if len(candidates) > 1 else 10.0
    per_attempts = 1 if len(candidates) > 1 else 2
    last_exc: Exception | None = None
    for cand in candidates:
        try:
            response = await _get_with_retry(client, cand, timeout=per_timeout, attempts=per_attempts)
            response.raise_for_status()
            body = response.text or ""
            content_type = (response.headers.get("content-type") or "").lower()
            head = body.lstrip()[:1]
            if head != "{":
                snippet = re.sub(r"\s+", " ", body.strip())[:120]
                raise ValueError(
                    f"更新的地址返回的不是 JSON 清单（content-type={content_type or '未知'}）：{snippet}"
                )
            manifest = json.loads(body)
            if not isinstance(manifest, dict):
                raise ValueError("更新清单必须是 JSON 对象")
            return manifest
        except Exception as exc:
            last_exc = exc
            continue
    assert last_exc is not None
    raise last_exc


def resolve_url(url: str, source: str) -> str:
    """相对地址基于清单所在位置解析（清单可整体搬到任意域名）。"""
    text = (url or "").strip()
    if not text:
        return text
    if text.startswith(("http://", "https://", "file://")):
        return text
    if len(text) > 2 and text[1] == ":":  # Windows 绝对路径
        return text
    if source.startswith(("http://", "https://", "file://")):
        resolved = urljoin(source, text)
        base_query = urlparse(source).query
        if base_query and not urlparse(resolved).query:
            parsed = urlparse(resolved)
            resolved = urlunparse(parsed._replace(query=base_query))
        return resolved
    if source:
        try:
            return str((Path(source).parent / text).resolve())
        except OSError:
            return text
    return text


def normalize_manifest(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """把 v1 / v2 清单统一成 versions 列表（按版本号降序）。"""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(entry: dict[str, Any]) -> None:
        version = str(entry.get("version") or "").strip()
        if not version or version in seen:
            return
        seen.add(version)
        rows.append({
            "version": version,
            "url": entry.get("url"),
            "sha256": entry.get("sha256"),
            "notes": entry.get("notes"),
            "size": int(entry.get("size") or 0),
        })

    for entry in manifest.get("versions") or []:
        if isinstance(entry, dict):
            add(entry)
    add(manifest)  # 顶层作为兜底 / 最新版

    def key(row: dict[str, Any]) -> tuple:
        # 与 _newer 用同一套规则，避免两处比较结果不一致
        return _version_key(row.get("version"))

    rows.sort(key=key, reverse=True)
    return rows


# ---------------------------------------------------------------- 检查
async def check(source: str, client: httpx.AsyncClient) -> dict[str, Any]:
    # 下载/应用更新期间不动状态：否则进度条会被一次自动检查冲掉
    if STATE.get("stage") in BUSY_STAGES:
        return status() | {"error": "正在下载更新包，等它完成后再检查"}
    STATE.update(stage="checking", error=None, source=source or None)
    if not source or not source.strip():
        STATE.update(stage="idle", error=None)
        return status()
    try:
        manifest = await _fetch_manifest(source, client)
    except httpx.HTTPStatusError as exc:
        STATE.update(stage="idle", error=_status_error(exc.response))
        return status()
    except RETRY_ERRORS as exc:
        STATE.update(
            stage="idle",
            error=f"无法连接更新源与内置国内镜像（{type(exc).__name__}），请检查网络连接",
        )
        return status()
    except FileNotFoundError as exc:
        STATE.update(stage="idle", error=str(exc))
        return status()
    except ValueError as exc:
        STATE.update(stage="idle", error=str(exc))
        return status()
    except Exception as exc:
        detail = str(exc) or type(exc).__name__
        STATE.update(stage="idle", error=f"检查失败：{detail}")
        return status()

    versions = normalize_manifest(manifest)
    for row in versions:
        row["url"] = resolve_url(row.get("url") or "", source)
    if not versions:
        STATE.update(stage="idle", error="更新清单缺少 version 字段")
        return status()

    latest_row = versions[0]
    latest = latest_row["version"]
    STATE.update(
        versions=versions, latest=latest, source=source,
        notes=latest_row.get("notes"), size=latest_row.get("size") or 0,
        url=latest_row.get("url"), sha256=latest_row.get("sha256"),
    )
    if _newer(latest, APP_VERSION):
        STATE.update(stage="available", target=latest, error=None)
    else:
        STATE.update(stage="idle", target=None, error=None)
    return status()


def pick(version: str | None) -> dict[str, Any]:
    """选定要安装的版本（允许选旧版本做回退测试）。"""
    version = (version or "").strip()
    if not version:
        STATE.update(error="请先选择版本")
        return status()
    row = next((r for r in STATE.get("versions") or [] if r["version"] == version), None)
    if not row:
        STATE.update(error=f"清单里没有版本 {version}")
        return status()
    if not row.get("url"):
        STATE.update(error=f"版本 {version} 缺少下载地址")
        return status()
    STATE.update(
        target=version, url=row["url"], notes=row.get("notes"),
        size=row.get("size") or 0, sha256=row.get("sha256"), error=None,
    )
    if STATE.get("stage") in ("idle", "available", "ready", "error"):
        STATE.update(stage="available")
    return status()


# ---------------------------------------------------------------- 导入
def import_source(path: str) -> dict[str, Any]:
    """校验一个本地清单文件；合法则返回预览信息（由调用方决定是否写入设置）。"""
    candidate = _local_path(str(path or "").strip().strip('"')) or Path(
        (path or "").strip().strip('"')
    )
    if not candidate.exists() or not candidate.is_file():
        return {"ok": False, "error": f"文件不存在：{path}"}
    try:
        manifest = json.loads(candidate.read_text("utf-8"))
    except Exception as exc:
        return {"ok": False, "error": f"不是合法的 JSON 清单：{exc}"}
    versions = normalize_manifest(manifest)
    if not versions:
        return {"ok": False, "error": "清单缺少 version 字段"}
    return {
        "ok": True,
        "path": str(candidate),
        "latest": versions[0]["version"],
        "notes": versions[0].get("notes"),
        "versions": [row["version"] for row in versions],
    }


# ---------------------------------------------------------------- 下载
async def _download_remote(
    client: httpx.AsyncClient,
    url: str,
    part: Path,
    expected_total: int,
    attempts: int = 8,
) -> None:
    """支持多镜像轮询 + HTTP Range 断点续传与断线自动重试的流式下载。"""
    timeout = httpx.Timeout(connect=12, read=45, write=60, pool=20)
    candidates = _release_candidates(url)
    last_error: Exception | None = None

    for attempt in range(attempts):
        cand_url = candidates[attempt % len(candidates)]
        done = part.stat().st_size if part.exists() else 0
        if expected_total > 0 and done >= expected_total:
            STATE["progress"] = 99
            return

        headers = {"Range": f"bytes={done}-"} if done > 0 else {}
        try:
            async with _public_stream(client, cand_url, headers=headers, timeout=timeout) as response:
                if response.status_code == 416 and done > 0:
                    if expected_total > 0 and done >= expected_total:
                        STATE["progress"] = 99
                        return
                    part.unlink(missing_ok=True)
                    done = 0
                    continue

                if response.status_code in RETRY_STATUS and attempt < attempts - 1:
                    last_error = httpx.HTTPStatusError(
                        _status_error(response), request=response.request, response=response
                    )
                    await asyncio.sleep(min(5.0, 0.8 * (1.5**attempt)))
                    continue

                response.raise_for_status()

                resumed = done > 0 and response.status_code == 206
                mode = "ab" if resumed else "wb"
                if not resumed:
                    done = 0
                    total = int(response.headers.get("content-length") or expected_total or 0)
                else:
                    clen = int(response.headers.get("content-length") or 0)
                    total = expected_total or (done + clen if clen else 0)

                if total:
                    STATE["progress"] = min(99, int(done / total * 100))
                if done > MAX_UPDATE_BYTES or (total and total > MAX_UPDATE_BYTES):
                    raise ValueError("更新包超过 512 MB 安全限制")

                with open(part, mode) as handle:
                    async for chunk in response.aiter_bytes(256 * 1024):
                        handle.write(chunk)
                        done += len(chunk)
                        if done > MAX_UPDATE_BYTES:
                            raise ValueError("更新包超过 512 MB 安全限制")
                        if total:
                            STATE["progress"] = min(99, int(done / total * 100))

                if total > 0 and done < total:
                    raise httpx.ReadError(f"连接提前中断（已收 {done}/{total} 字节）")
                return
        except RETRY_ERRORS as exc:
            last_error = exc
            if attempt >= attempts - 1:
                raise
            await asyncio.sleep(min(5.0, 0.8 * (1.5**attempt)))

    if last_error:
        raise last_error


async def download(client: httpx.AsyncClient, version: str | None = None) -> dict[str, Any]:
    if version:
        picked = pick(version)
        if picked.get("error"):
            return picked
    url = STATE.get("url")
    if not url:
        STATE.update(error="没有可用的更新地址，请先检查更新")
        return status()

    STATE.update(stage="downloading", progress=0, error=None)
    # 快照：下载途中用户改选版本，也不会把校验目标换成别的包
    target_ver = str(STATE.get("target") or "latest")
    safe_ver = re.sub(r"[^0-9A-Za-z._-]+", "_", target_ver)
    _PENDING_SHA.update(sha256=STATE.get("sha256"), version=STATE.get("target"))
    expected_total = int(STATE.get("size") or 0)

    STAGING.mkdir(parents=True, exist_ok=True)
    target = STAGING / "update.zip"
    part = STAGING / f"update-{safe_ver}.zip.part"
    for stale in STAGING.glob("update-*.zip.part"):
        if stale != part:
            stale.unlink(missing_ok=True)

    try:
        local = _local_path(str(url))
        if local is not None:
            shutil.copyfile(local, part)
            STATE["progress"] = 100
        else:
            await _download_remote(client, str(url), part, expected_total)
        _verify(part)
        os.replace(part, target)
        _extract(target)
        STATE.update(stage="ready", progress=100, error=None)
    except ValueError as exc:
        # 校验失败或压缩包异常：清理坏的断点文件，下次重下
        part.unlink(missing_ok=True)
        STATE.update(stage="error", error=f"下载失败：{exc}")
    except httpx.HTTPStatusError as exc:
        STATE.update(stage="error", error=f"下载失败：{_status_error(exc.response)}")
    except Exception as exc:
        detail = str(exc) or type(exc).__name__
        hint = "（已保留断点，可点击重试继续下载，或在「代理」中配置本地代理）" if part.exists() else ""
        STATE.update(stage="error", error=f"下载失败：{detail}{hint}")
    return status()


def _verify(target: Path) -> None:
    # 用下载开始时的快照，而不是可能已被改写的全局状态
    expected = _PENDING_SHA.get("sha256")
    if not expected:
        return
    digest = hashlib.sha256()
    with open(target, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest().lower() != str(expected).lower():
        raise ValueError("更新包校验失败（sha256 与清单不一致）")


def _extract(target: Path) -> None:
    payload = STAGING / "payload"
    if payload.exists():
        shutil.rmtree(payload, ignore_errors=True)
    payload.mkdir(parents=True, exist_ok=True)
    base = payload.resolve()
    with zipfile.ZipFile(target) as archive:
        for member in archive.infolist():
            destination = (payload / member.filename).resolve()
            if destination != base and base not in destination.parents:
                raise ValueError(f"更新包包含非法路径：{member.filename}")
        archive.extractall(payload)


def apply() -> dict[str, Any]:
    if STATE.get("stage") != "ready":
        STATE.update(error="更新包尚未就绪")
        return status()
    if not getattr(sys, "frozen", False):
        STATE.update(error="开发模式不支持自更新，请使用打包版")
        return status()

    app_dir = Path(sys.executable).parent
    payload = STAGING / "payload"
    if not (payload / Path(sys.executable).name).exists() and not list(payload.glob("*.exe")):
        STATE.update(error="更新包缺少主程序")
        return status()

    pid = os.getpid()
    exe_name = Path(sys.executable).name
    # onefile 父进程的环境变量会污染重启后的子进程，脚本外先剥掉
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_MEIPASS", "_PYI"))}

    # 必须用 PowerShell + UTF-8(BOM)，不能再用 cmd + xcopy：
    # 默认数据目录 D:\Ferry数据 含中文，cmd 批处理按 ANSI 写入会把路径写坏，
    # 导致自更新在中文路径下静默失败。
    script = STAGING / "apply.ps1"
    apply_log = STAGING / "apply.log"

    def quote(value: Path | str) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    # 旧脚本用 SilentlyContinue：复制被占用文件时静默跳过，重启后版本没变，
    # 用户以为更新成功。这里改为失败必记录 + 多次重试 + 失败不重启。
    lines = [
        "$ErrorActionPreference = 'Stop'",
        f"$log = {quote(apply_log)}",
        "function Write-Log([string]$m) {",
        "  try { Add-Content -LiteralPath $log -Value "
        "((Get-Date).ToString('yyyy-MM-dd HH:mm:ss') + ' ' + $m) -Encoding UTF8 } catch {}",
        "}",
        f"$targetPid = {pid}",
        f"$payload = {quote(payload)}",
        f"$appDir = {quote(app_dir)}",
        f"$exeName = {quote(exe_name)}",
        "Write-Log ('apply start pid=' + $targetPid + ' appDir=' + $appDir)",
        "$deadline = (Get-Date).AddSeconds(180)",
        "while ((Get-Process -Id $targetPid -ErrorAction SilentlyContinue) "
        "-and ((Get-Date) -lt $deadline)) { Start-Sleep -Milliseconds 400 }",
        "if (Get-Process -Id $targetPid -ErrorAction SilentlyContinue) {",
        "  Write-Log 'old process still alive after deadline, force stop'",
        "  Stop-Process -Id $targetPid -Force -ErrorAction SilentlyContinue",
        "  Start-Sleep -Seconds 1",
        "}",
        "$ok = $false",
        "for ($i = 1; $i -le 10; $i++) {",
        "  try {",
        "    Get-ChildItem -LiteralPath $payload -Force | "
        "Copy-Item -Destination $appDir -Recurse -Force -ErrorAction Stop",
        "    $ok = $true",
        "    Write-Log ('copy ok on attempt ' + $i)",
        "    break",
        "  } catch {",
        "    Write-Log ('copy attempt ' + $i + ' failed: ' + $_.Exception.Message)",
        "    Start-Sleep -Seconds 2",
        "  }",
        "}",
        "if (-not $ok) {",
        "  Write-Log 'copy failed after 10 attempts, abort (old version kept)'",
        "  exit 1",
        "}",
        # Copy-Item -Force 会「先删后写」：文件被占用/被安全软件拦截时，
        # 目标可能已经被删掉而写入失败，甚至 10 次重试全部命中同一个文件，
        # 最终留下一个缺文件的安装（曾导致 cryptography 的 _rust.pyd 消失、
        # 后端完全起不来）。复制完必须逐个确认关键文件还在。
        "$required = @(",
        "  'Ferry.exe',",
        "  '_internal\\python313.dll',",
        "  '_internal\\cryptography\\hazmat\\bindings\\_rust.pyd'",
        ")",
        "$missing = @()",
        "foreach ($rel in $required) {",
        "  if (-not (Test-Path -LiteralPath (Join-Path $appDir $rel))) { $missing += $rel }",
        "}",
        "if ($missing.Count -gt 0) {",
        "  Write-Log ('verify failed, missing: ' + ($missing -join ', ') + ' -> abort restart')",
        "  exit 2",
        "}",
        "Write-Log 'verify ok'",
        "Start-Process -FilePath (Join-Path $appDir $exeName) -WorkingDirectory $appDir",
        "Write-Log 'restart launched'",
        "Start-Sleep -Milliseconds 500",
        f"Remove-Item -LiteralPath {quote(script)} -Force -ErrorAction SilentlyContinue",
    ]
    script.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8-sig")
    subprocess.Popen(
        [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(script),
        ],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        cwd=str(STAGING),
        env=env,
    )
    STATE.update(stage="applying")
    return status()
