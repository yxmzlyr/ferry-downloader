"""夸克网盘支持：分享目录浏览、批量转存直链、扫码登录与本机浏览器登录态导入。

公开分享无需登录即可浏览目录；真正下载需要用户自己的夸克登录态：
- 偏好设置里「一键登录夸克」：调用夸克官方扫码登录接口，在应用内显示二维码，
  用户用夸克 App 扫码确认后，自动保存本机 Cookie，无需手工 F12 复制。
- 也可复用「浏览器 Cookie」选项（Edge / Chrome / Firefox / Brave）或 cookies.txt。
- 选中文件/文件夹后，后端转存到用户自己的网盘并换取直链，交给 Ferry 原有 HTTP 分段引擎。
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
import time
import uuid
from http.cookiejar import MozillaCookieJar
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from .net import effective_proxy
from .resolver import ResolvedLink, register

_SHARE_ID_RE = re.compile(r"/s/([0-9A-Za-z]+)")
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
# 夸克 PC 客户端专用 UA：绕过大文件下载的 23018 限制。
# 与社区 QuarkDownloaderPro / gopeed-extension-quark 使用的客户端标识一致，
# 仅用于 file/download 与 sharepage/save 这类需要客户端身份才能放行的接口。
_PC_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) quark-cloud-drive/2.5.20 Chrome/100.0.4896.160 "
    "Electron/18.3.5.4-b478491100 Safari/537.36 Channel/pckk_other_ch"
)
_SHARE_API = "https://drive-h.quark.cn/1/clouddrive"
_PC_API = "https://drive-pc.quark.cn/1/clouddrive"
_LOGIN_API = "https://uop.quark.cn/cas/ajax"
_QR_LANDING = "https://su.quark.cn/4_eMHBJ"
_BASE_HEADERS = {
    "User-Agent": _UA,
    "Referer": "https://pan.quark.cn/",
    "Origin": "https://pan.quark.cn",
    "Accept": "application/json, text/plain, */*",
}
_PAGE_SIZE = 50
_MAX_PAGES = 200
_MAX_FILES = 10000
_QR_SESSIONS: dict[str, dict[str, Any]] = {}
_BROWSER_CACHE: dict[str, tuple[float, str]] = {}
_BROWSER_CACHE_TTL = 120.0
_PUUS_RE = re.compile(r"^\s*([^=;\s]+)\s*=\s*([^;]*)")
_SESSION_COOKIE_KEYS = ("__puus", "__pus", "__kp", "__kps")


class QuarkError(Exception):
    """可直接展示给用户的夸克接口错误。"""


def _new_client(proxy: str | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        proxy=effective_proxy(proxy),
        trust_env=False,
        timeout=httpx.Timeout(20.0, connect=15.0),
        headers=_BASE_HEADERS,
    )


def _network_reason(exc: httpx.HTTPError, proxy: str | None = None) -> str:
    detail = str(exc).strip()
    if isinstance(exc, httpx.TransportError):
        if effective_proxy(proxy):
            hint = "请检查网络，或切换代理节点 / 将 quark.cn 设为直连后重试"
        else:
            hint = "请检查网络后重试"
        tech = type(exc).__name__ + (f": {detail}" if detail else "")
        if isinstance(exc, httpx.TimeoutException):
            kind = "连接超时" if isinstance(exc, httpx.ConnectTimeout) else "响应超时"
            return f"{kind}（{hint}；{tech}）"
        if isinstance(exc, httpx.NetworkError):
            return f"连接夸克失败（{hint}；{tech}）"
        return f"网络请求异常（{hint}；{tech}）"
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


def _network_error(action: str, exc: httpx.HTTPError, proxy: str | None = None) -> str:
    return f"{action}失败：{_network_reason(exc, proxy)}"


def _api_ok(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    code = data.get("code")
    if code is not None:
        return code == 0
    status = data.get("status")
    return status in (200, 2000000) or (isinstance(status, int) and 200 <= status < 300)


def _api_message(data: Any, fallback: str) -> str:
    if isinstance(data, dict):
        for key in ("message", "msg", "error"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return fallback


def _parse_json(resp: httpx.Response, action: str) -> dict[str, Any]:
    if resp.status_code >= 400:
        raise QuarkError(f"{action}失败（HTTP {resp.status_code}）")
    try:
        data = resp.json()
    except ValueError as exc:
        raise QuarkError(f"{action}失败：返回内容不是 JSON") from exc
    if not isinstance(data, dict):
        raise QuarkError(f"{action}失败：返回格式异常")
    if not _api_ok(data):
        raise QuarkError(f"{action}失败：{_api_message(data, '接口返回异常')}")
    return data


def _extract_share_params(url: str, passcode: str | None = None) -> tuple[str | None, str]:
    try:
        parsed = urlparse(str(url or "").strip())
    except ValueError:
        return None, ""
    match = _SHARE_ID_RE.search(parsed.path)
    pwd_id = match.group(1) if match else None
    query = parse_qs(parsed.query)
    query_pwd = str((query.get("pwd") or query.get("passcode") or [""])[0]).strip()
    explicit = str(passcode or "").strip()
    return pwd_id, explicit or query_pwd


def _is_dir(item: dict[str, Any]) -> bool:
    return bool(item.get("dir")) or item.get("file_type") == 0


def _public_item(raw: dict[str, Any], parent_fid: str) -> dict[str, Any]:
    size = raw.get("size")
    try:
        size_int = int(size or 0)
    except (TypeError, ValueError):
        size_int = 0
    return {
        "fid": str(raw.get("fid") or ""),
        "name": str(raw.get("file_name") or raw.get("name") or "未命名文件").strip(),
        "is_dir": _is_dir(raw),
        "size": size_int,
        "share_fid_token": str(raw.get("share_fid_token") or ""),
        "parent_fid": parent_fid,
        "category": str(raw.get("obj_category") or ""),
    }


async def _fetch_share_token(client: httpx.AsyncClient, pwd_id: str, passcode: str) -> dict[str, str]:
    resp = await client.post(
        f"{_SHARE_API}/share/sharepage/token",
        params={"pr": "ucpro", "fr": "pc"},
        json={"pwd_id": pwd_id, "passcode": passcode, "support_visit_limit_private_share": True},
    )
    data = _parse_json(resp, "夸克分享解析")
    info = data.get("data") or {}
    stoken = str(info.get("stoken") or "")
    if not stoken:
        raise QuarkError("夸克分享解析失败：未返回有效访问令牌（stoken）")
    return {"stoken": stoken, "title": str(info.get("title") or "").strip()}


async def _fetch_share_items(
    client: httpx.AsyncClient,
    pwd_id: str,
    stoken: str,
    pdir_fid: str = "0",
    *,
    max_pages: int = _MAX_PAGES,
) -> tuple[list[dict[str, Any]], bool]:
    items: list[dict[str, Any]] = []
    seen_fids: set[str] = set()
    truncated = False
    for page in range(1, max_pages + 1):
        resp = await client.get(
            f"{_SHARE_API}/share/sharepage/detail",
            params={
                "pr": "ucpro",
                "fr": "pc",
                "pwd_id": pwd_id,
                "stoken": stoken,
                "pdir_fid": pdir_fid,
                "force": "0",
                "_page": str(page),
                "_size": str(_PAGE_SIZE),
                "_fetch_total": "1",
                "_sort": "file_type:asc,file_name:asc",
                "ver": "2",
                "fetch_share_full_path": "0",
            },
        )
        data = _parse_json(resp, "读取夸克分享目录")
        batch = list((data.get("data") or {}).get("list") or [])
        if not batch:
            break
        added = 0
        for raw in batch:
            fid = str(raw.get("fid") or "")
            if not fid or fid in seen_fids:
                continue
            seen_fids.add(fid)
            items.append(raw)
            added += 1
            if len(items) >= _MAX_FILES:
                truncated = True
                break
        if truncated or len(batch) < _PAGE_SIZE:
            break
        if added == 0:
            break
        if page == max_pages:
            truncated = True
    return items, truncated


async def list_share(
    url: str,
    passcode: str | None = None,
    pdir_fid: str = "0",
    proxy: str | None = None,
) -> dict[str, Any]:
    """列出指定目录（默认根目录）的全部条目，供前端文件树浏览。"""
    pwd_id, pwd = _extract_share_params(url, passcode)
    if not pwd_id:
        raise QuarkError("无法从链接中识别夸克分享 ID（应为 https://pan.quark.cn/s/...）")
    try:
        async with _new_client(proxy) as client:
            info = await _fetch_share_token(client, pwd_id, pwd)
            raw_items, truncated = await _fetch_share_items(
                client, pwd_id, info["stoken"], str(pdir_fid or "0")
            )
    except QuarkError:
        raise
    except httpx.HTTPError as exc:
        raise QuarkError(_network_error("读取夸克分享", exc, proxy)) from exc
    items = [_public_item(raw, str(pdir_fid or "0")) for raw in raw_items]
    items = [item for item in items if item["fid"]]
    return {
        "share_id": pwd_id,
        "title": info["title"] or (items[0]["name"] if items else "夸克分享"),
        "pdir_fid": str(pdir_fid or "0"),
        "items": items,
        "truncated": truncated,
    }


async def expand_selection(
    url: str,
    passcode: str | None,
    selections: list[dict[str, Any]],
    proxy: str | None = None,
) -> dict[str, Any]:
    """把前端勾选的条目（文件或文件夹）展开成待下载文件清单。

    只信任 fid/parent_fid，文件名、大小和 share_fid_token 均从分享接口重新获取。
    """
    pwd_id, pwd = _extract_share_params(url, passcode)
    if not pwd_id:
        raise QuarkError("无法从链接中识别夸克分享 ID")
    files: list[dict[str, Any]] = []
    seen: set[str] = set()
    errors: list[str] = []
    truncated_any = False

    async def add_file(item: dict[str, Any]) -> None:
        if item["fid"] in seen:
            return
        if len(files) >= _MAX_FILES:
            raise QuarkError(f"一次最多选择 {_MAX_FILES} 个文件")
        seen.add(item["fid"])
        files.append(item)

    try:
        async with _new_client(proxy) as client:
            info = await _fetch_share_token(client, pwd_id, pwd)
            stoken = info["stoken"]
            cache: dict[str, tuple[list[dict[str, Any]], bool]] = {}

            async def get_dir(fid: str) -> tuple[list[dict[str, Any]], bool]:
                fid = str(fid or "0")
                if fid not in cache:
                    raw_items, truncated = await _fetch_share_items(client, pwd_id, stoken, fid)
                    cache[fid] = (
                        [_public_item(raw, fid) for raw in raw_items if raw.get("fid")],
                        truncated,
                    )
                return cache[fid]

            for selection in selections:
                fid = str(selection.get("fid") or "").strip()
                if not fid:
                    continue
                parent = str(selection.get("parent_fid") or "0")
                listing, truncated = await get_dir(parent)
                truncated_any = truncated_any or truncated
                item = next((entry for entry in listing if entry["fid"] == fid), None)
                if item is None:
                    errors.append(f"条目不存在或已被移动：{fid}")
                    continue
                if not item["is_dir"]:
                    await add_file(item)
                    continue
                queue: list[dict[str, Any]] = [item]
                visited: set[str] = set()
                while queue:
                    folder = queue.pop(0)
                    if folder["fid"] in visited:
                        continue
                    visited.add(folder["fid"])
                    children, truncated = await get_dir(folder["fid"])
                    truncated_any = truncated_any or truncated
                    for child in children:
                        if child["is_dir"]:
                            queue.append(child)
                        else:
                            await add_file(child)
    except QuarkError:
        raise
    except httpx.HTTPError as exc:
        raise QuarkError(_network_error("读取分享目录", exc, proxy)) from exc

    return {"files": files, "errors": errors, "truncated": truncated_any}


async def _save_group(
    client: httpx.AsyncClient,
    pwd_id: str,
    stoken: str,
    cookie: str,
    parent_fid: str,
    files: list[dict[str, Any]],
) -> tuple[list[str], str]:
    """把同一源目录下的一批文件转存到用户网盘根目录，返回对应的新 fid。"""
    auth_headers = {"Cookie": cookie, "User-Agent": _PC_UA}
    resp = await client.post(
        f"{_PC_API}/share/sharepage/save",
        params={"pr": "ucpro", "fr": "pc"},
        headers=auth_headers,
        json={
            "fid_list": [item["fid"] for item in files],
            "fid_token_list": [item["share_fid_token"] for item in files],
            "to_pdir_fid": "0",
            "pwd_id": pwd_id,
            "stoken": stoken,
            "pdir_fid": parent_fid,
            "pdir_save_all": False,
            "exclude_fids": [],
            "scene": "link",
        },
    )
    refreshed_cookie = refresh_session_cookie(cookie, resp.headers.get("set-cookie"))
    save_data = _parse_json(resp, "夸克转存获取直链")
    data = save_data.get("data") or {}

    def _extract_fids(payload: dict[str, Any]) -> list[str]:
        save_as = payload.get("save_as") or {}
        fids = payload.get("save_as_top_fids") or (save_as.get("save_as_top_fids") if isinstance(save_as, dict) else None)
        return [str(value) for value in (fids or []) if value]

    saved_fids = _extract_fids(data)
    task_id = str(data.get("task_id") or "")
    if not saved_fids and task_id:
        for retry_idx in range(120):
            await asyncio.sleep(0.5)
            task_resp = await client.get(
                f"{_PC_API}/task",
                headers=auth_headers,
                params={"pr": "ucpro", "fr": "pc", "task_id": task_id, "retry_index": str(retry_idx)},
            )
            refreshed_cookie = refresh_session_cookie(refreshed_cookie, task_resp.headers.get("set-cookie"))
            task_data = _parse_json(task_resp, "夸克转存任务查询")
            task_payload = task_data.get("data") or {}
            status = task_payload.get("status")
            if status == 2:
                saved_fids = _extract_fids(task_payload)
                break
            if status == 3:
                raise QuarkError(f"夸克转存失败：{_api_message(task_payload, '任务失败')}")
        if not saved_fids:
            raise QuarkError("夸克转存任务超时，请稍后重试")

    if len(saved_fids) != len(files):
        raise QuarkError("夸克转存结果数量与选中文件不一致，请重试")
    return saved_fids, refreshed_cookie


async def _download_urls(
    client: httpx.AsyncClient,
    cookie: str,
    saved_fids: list[str],
) -> tuple[dict[str, str], str]:
    auth_headers = {"Cookie": cookie, "User-Agent": _PC_UA}
    params = {"pr": "ucpro", "fr": "pc", "sys": "win32", "ve": "2.5.56", "ut": "", "guid": ""}
    resp = await client.post(
        f"{_PC_API}/file/download",
        params=params,
        headers=auth_headers,
        json={"fids": saved_fids},
    )
    refreshed_cookie = refresh_session_cookie(cookie, resp.headers.get("set-cookie"))
    data = _parse_json(resp, "夸克直链获取")
    rows = data.get("data") or []
    result: dict[str, str] = {}
    for index, row in enumerate(rows if isinstance(rows, list) else []):
        if not isinstance(row, dict):
            continue
        url = str(row.get("download_url") or "")
        if not url:
            continue
        fid = str(row.get("fid") or "")
        if not fid and index < len(saved_fids):
            fid = saved_fids[index]
        if fid:
            result[fid] = url
    # 个别文件在批量响应里缺失时单独补查
    for saved_fid in saved_fids:
        if saved_fid in result:
            continue
        single = await client.post(
            f"{_PC_API}/file/download",
            params=params,
            headers=auth_headers,
            json={"fids": [saved_fid]},
        )
        refreshed_cookie = refresh_session_cookie(refreshed_cookie, single.headers.get("set-cookie"))
        single_data = _parse_json(single, "夸克直链获取")
        single_rows = single_data.get("data") or []
        if single_rows and isinstance(single_rows[0], dict):
            url = str(single_rows[0].get("download_url") or "")
            if url:
                result[saved_fid] = url
    return result, refreshed_cookie


def refresh_session_cookie(cookie: str, set_cookie: str | list[str] | None) -> str:
    """用响应里的 Set-Cookie 更新会话 Cookie（如 __puus），返回更新后的 Cookie 串。

    夸克会话 Cookie（__puus 等）会定期刷新；长批量下载时旧值过期会导致
    后续 file/download 返回 403。这里只在出现同名新值时替换，不新增其它键。
    """
    if not cookie or not set_cookie:
        return cookie
    headers = set_cookie if isinstance(set_cookie, list) else [set_cookie]
    updates: dict[str, str] = {}
    for raw in headers:
        match = _PUUS_RE.match(str(raw or ""))
        if not match:
            continue
        key, value = match.group(1), match.group(2).strip()
        if key in _SESSION_COOKIE_KEYS and value:
            updates[key] = value
    if not updates:
        return cookie
    pairs = []
    for part in cookie.split(";"):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        if key in updates:
            value = updates[key]
        pairs.append(f"{key}={value.strip()}")
    return "; ".join(pairs)


async def resolve_files(
    cookie: str,
    url: str,
    passcode: str | None,
    files: list[dict[str, Any]],
    proxy: str | None = None,
) -> dict[str, Any]:
    """把已展开的文件清单转存并换取下载直链。返回 {files, errors, title, cookie}。

    返回的 cookie 是本次会话刷新后的最新值（__puus 等），调用方应写回设置，
    使后续批量下载继续使用有效会话。
    """
    pwd_id, pwd = _extract_share_params(url, passcode)
    if not pwd_id:
        raise QuarkError("无法从链接中识别夸克分享 ID")
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in files:
        groups.setdefault(str(item.get("parent_fid") or "0"), []).append(item)
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    refreshed_cookie = cookie
    try:
        async with _new_client(proxy) as client:
            info = await _fetch_share_token(client, pwd_id, pwd)
            for parent_fid, group in groups.items():
                try:
                    saved_fids, refreshed_cookie = await _save_group(
                        client, pwd_id, info["stoken"], refreshed_cookie, parent_fid, group
                    )
                    urls, refreshed_cookie = await _download_urls(client, refreshed_cookie, saved_fids)
                    for original, saved_fid in zip(group, saved_fids):
                        link = urls.get(saved_fid, "")
                        if not link:
                            errors.append(f"{original['name']}：夸克接口未返回 download_url")
                            continue
                        results.append({**original, "url": link, "saved_fid": saved_fid})
                except QuarkError as exc:
                    names = "、".join(item["name"] for item in group[:3])
                    errors.append(f"{names}{' 等' if len(group) > 3 else ''}：{exc}")
    except QuarkError:
        raise
    except httpx.HTTPError as exc:
        raise QuarkError(_network_error("夸克网络请求", exc, proxy)) from exc
    return {"files": results, "errors": errors, "title": info["title"], "cookie": refreshed_cookie}


# --------------------------------------------------------------------- Cookie 读取
def _normalize_cookie(raw: Any) -> str:
    text = str(raw or "").strip()
    return re.sub(r"[\r\n]+", " ", text)


def _jar_to_cookie(jar: Any) -> str:
    pairs: dict[str, str] = {}
    for cookie in jar:
        domain = str(getattr(cookie, "domain", "") or "").lower()
        if "quark.cn" not in domain:
            continue
        name = str(getattr(cookie, "name", "") or "")
        value = getattr(cookie, "value", None)
        if name and value is not None:
            pairs[name] = str(value)
    return "; ".join(f"{name}={value}" for name, value in pairs.items())


def extract_cookie_from_file(path: str) -> str:
    file_path = str(path or "").strip()
    if not file_path:
        return ""
    jar = MozillaCookieJar(file_path)
    jar.load(ignore_discard=True, ignore_expires=True)
    return _jar_to_cookie(jar)


def _extract_browser_cookie_sync(browser: str) -> str:
    from yt_dlp.cookies import extract_cookies_from_browser

    logger = logging.getLogger("ferry.quark.cookies")
    try:
        jar = extract_cookies_from_browser(browser, logger=logger)
    except Exception as exc:  # yt-dlp 抛出 DownloadError / 文件不存在等
        message = str(exc)
        if "Could not copy" in message or isinstance(exc, PermissionError):
            raise QuarkError(
                f"读取 {browser} Cookie 失败：浏览器正在运行并锁定 Cookie 数据库。"
                "请关闭浏览器后重试，或直接用「一键登录夸克」扫码。"
            ) from exc
        if "could not find" in message.lower() or isinstance(exc, FileNotFoundError):
            raise QuarkError(f"读取 {browser} Cookie 失败：未找到该浏览器的 Cookie 数据库，请先登录 pan.quark.cn") from exc
        raise QuarkError(f"读取 {browser} Cookie 失败：{message[:160]}") from exc
    cookie = _jar_to_cookie(jar)
    if not cookie:
        raise QuarkError(f"未在 {browser} 中找到夸克网盘 Cookie，请先在浏览器登录 pan.quark.cn")
    return cookie


async def cookie_from_browser(browser: str) -> str:
    name = str(browser or "").strip().lower()
    if not name:
        raise QuarkError("请先选择要读取的浏览器")
    now = time.monotonic()
    cached = _BROWSER_CACHE.get(name)
    if cached and now - cached[0] < _BROWSER_CACHE_TTL:
        return cached[1]
    cookie = await asyncio.to_thread(_extract_browser_cookie_sync, name)
    _BROWSER_CACHE[name] = (now, cookie)
    return cookie


async def effective_cookie(settings: dict[str, Any]) -> tuple[str, str, str]:
    """按优先级取夸克登录态：已保存 Cookie → cookies.txt → 浏览器 Cookie。"""
    stored = _normalize_cookie(settings.get("quark_cookie"))
    if stored:
        return stored, "settings", ""
    cookie_file = str(settings.get("cookie_file") or "").strip()
    if cookie_file:
        try:
            from_file = await asyncio.to_thread(extract_cookie_from_file, cookie_file)
        except Exception:
            from_file = ""
        if from_file:
            return from_file, "cookie_file", ""
    browser = str(settings.get("cookie_browser") or "").strip().lower()
    if browser:
        try:
            from_browser = await cookie_from_browser(browser)
        except QuarkError as exc:
            return "", "browser", str(exc)
        if from_browser:
            return from_browser, "browser", ""
    return "", "", ""


async def validate_cookie(cookie: str, proxy: str | None = None) -> tuple[bool, str, str]:
    try:
        async with _new_client(proxy) as client:
            resp = await client.get(
                "https://pan.quark.cn/account/info",
                params={"fr": "pc", "platform": "pc"},
                headers={"Cookie": cookie},
            )
            if resp.status_code >= 400:
                return False, "", f"HTTP {resp.status_code}"
            data = resp.json()
    except httpx.HTTPError as exc:
        return False, "", _network_error("查询夸克登录态", exc, proxy)
    except ValueError:
        return False, "", "返回内容不是 JSON"
    if not isinstance(data, dict):
        return False, "", "Cookie 已失效"
    code = data.get("code")
    status = data.get("status")
    if data.get("success") is False or (isinstance(code, int) and code != 0) or (
        isinstance(status, int) and status not in (200, 2000000)
    ):
        return False, "", _api_message(data, "Cookie 已失效")
    info = data.get("data") or {}
    members = info.get("members") if isinstance(info, dict) else None
    nickname = ""
    if isinstance(info, dict):
        nickname = str(info.get("nickname") or info.get("nick_name") or "")
    if not nickname and isinstance(members, dict):
        nickname = str(members.get("nickname") or members.get("nick_name") or "")
    return True, nickname, ""


# --------------------------------------------------------------------- 扫码登录
def _purge_qr_sessions(now: float) -> None:
    stale = [sid for sid, item in _QR_SESSIONS.items() if now - float(item.get("created") or 0) > 1800]
    for sid in stale:
        _QR_SESSIONS.pop(sid, None)


def _qr_svg_data_uri(payload: str) -> str:
    import segno

    qr = segno.make(payload, error="m")
    buffer = io.BytesIO()
    qr.save(buffer, kind="svg", scale=6, border=2, dark="#17181a", light="#fffdf7")
    return "data:image/svg+xml;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _qr_public(session: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": session.get("status") or "waiting",
        "message": session.get("message") or "",
        "nickname": session.get("nickname") or "",
    }


async def start_qr_login(proxy: str | None = None) -> dict[str, Any]:
    route_proxy = effective_proxy(proxy)
    try:
        async with _new_client(route_proxy) as client:
            resp = await client.get(
                f"{_LOGIN_API}/getTokenForQrcodeLogin",
                params={"client_id": "532", "v": "1.2", "request_id": str(uuid.uuid4())},
            )
            data = _parse_json(resp, "获取夸克登录二维码")
            members = (data.get("data") or {}).get("members") or {}
            token = str(members.get("token") or "")
            if not token:
                raise QuarkError("夸克登录接口未返回二维码 token")
            qr_url = f"{_QR_LANDING}?{urlencode({'token': token, 'client_id': '532', 'ssb': 'weblogin', 'uc_param_str': '', 'uc_biz_str': 'S:custom|OPT:SAREA@0|OPT:IMMERSIVE@1|OPT:BACK_BTN_STYLE@0'})}"
            session_id = uuid.uuid4().hex
            now = time.monotonic()
            session = {
                "id": session_id,
                "token": token,
                "created": now,
                "expires_at": now + 300.0,
                "status": "waiting",
                "message": "请使用夸克 App 扫描二维码并确认登录",
                "nickname": "",
                "cookie": "",
                "proxy": route_proxy or "",
            }
            _QR_SESSIONS[session_id] = session
            _purge_qr_sessions(now)
            return {
                "session_id": session_id,
                "image": _qr_svg_data_uri(qr_url),
                "expires_in": 300,
                "status": "waiting",
                "message": session["message"],
            }
    except QuarkError:
        raise
    except httpx.HTTPError as exc:
        raise QuarkError(_network_error("获取夸克登录二维码", exc, route_proxy)) from exc


async def _exchange_ticket(ticket: str, proxy: str | None = None) -> tuple[str, str, str]:
    try:
        async with _new_client(proxy) as client:
            resp = await client.get(
                "https://pan.quark.cn/account/info",
                params={"st": ticket, "lw": "scan"},
            )
            if resp.status_code >= 400:
                return "", "", f"获取夸克登录信息失败（HTTP {resp.status_code}）"
            data = resp.json()
            cookie = _jar_to_cookie(client.cookies.jar)
    except httpx.HTTPError as exc:
        return "", "", _network_error("获取夸克登录信息", exc, proxy)
    except ValueError:
        return "", "", "夸克登录接口返回异常"
    if not isinstance(data, dict):
        return "", "", "夸克登录接口返回异常"
    code = data.get("code")
    status = data.get("status")
    if (isinstance(code, int) and code != 0) or (
        isinstance(status, int) and status not in (200, 2000000)
    ) or data.get("success") is False:
        return "", "", _api_message(data, "夸克登录失败")
    info = data.get("data") or {}
    nickname = ""
    if isinstance(info, dict):
        nickname = str(info.get("nickname") or info.get("nick_name") or "")
    if not any(f"{name}=" in cookie for name in ("__pus", "__puus", "__kps", "__kp")):
        return "", nickname, "登录成功，但未取得夸克 Cookie，请重试"
    return cookie, nickname, ""


async def poll_qr_login(session_id: str) -> dict[str, Any]:
    session = _QR_SESSIONS.get(str(session_id or ""))
    if not session:
        return {"status": "expired", "message": "二维码已失效，请重新获取", "nickname": ""}
    if session.get("status") in ("success", "expired", "error"):
        return _qr_public(session)
    if time.monotonic() > float(session.get("expires_at") or 0):
        session["status"] = "expired"
        session["message"] = "二维码已过期，请重新获取"
        return _qr_public(session)
    route_proxy = str(session.get("proxy") or "").strip() or None
    try:
        async with _new_client(route_proxy) as client:
            resp = await client.get(
                f"{_LOGIN_API}/getServiceTicketByQrcodeToken",
                params={
                    "client_id": "532",
                    "v": "1.2",
                    "token": session["token"],
                    "request_id": str(uuid.uuid4()),
                },
            )
            if resp.status_code >= 400:
                return {"status": "waiting", "message": f"登录状态查询失败（HTTP {resp.status_code}）", "nickname": ""}
            data = resp.json()
    except httpx.HTTPError as exc:
        return {
            "status": "waiting",
            "message": f"网络波动，稍后重试（{_network_reason(exc, route_proxy)}）",
            "nickname": "",
        }
    except ValueError:
        return {"status": "waiting", "message": "登录状态返回异常，稍后重试", "nickname": ""}

    status_code = data.get("status")
    members = (data.get("data") or {}).get("members") or {}
    ticket = str(members.get("service_ticket") or "")
    if status_code == 2000000 and ticket:
        cookie, nickname, error = await _exchange_ticket(ticket, route_proxy)
        if not cookie:
            return {"status": "error", "message": error or "获取夸克 Cookie 失败，请重试", "nickname": ""}
        session.update(status="success", cookie=cookie, nickname=nickname, message="登录成功")
        return _qr_public(session)
    if status_code == 2000001:
        session["message"] = "已扫码，请在夸克 App 中确认登录"
        return {"status": "scanned", "message": session["message"], "nickname": ""}
    if status_code == 50004002:
        session["status"] = "expired"
        session["message"] = "二维码已过期，请重新获取"
        return _qr_public(session)
    if status_code == 50004003:
        session["status"] = "error"
        session["message"] = _api_message(data, "登录失败，请重试")
        return _qr_public(session)
    if status_code == 50004004:
        session["status"] = "error"
        session["message"] = _api_message(data, "已取消登录")
        return _qr_public(session)
    if status_code == 50004001:
        return {"status": "waiting", "message": "请使用夸克 App 扫描二维码并确认登录", "nickname": ""}
    return {"status": "waiting", "message": _api_message(data, "等待扫码登录"), "nickname": ""}


# --------------------------------------------------------------------- 单链接解析器（旧入口兼容）
async def _find_first_file(
    client: httpx.AsyncClient,
    pwd_id: str,
    stoken: str,
) -> tuple[str, dict[str, Any] | None, str, int]:
    root_items, _ = await _fetch_share_items(client, pwd_id, stoken, "0")
    if not root_items:
        return "", None, "0", 0
    display_name = str(root_items[0].get("file_name") or "").strip()
    for item in root_items:
        if not _is_dir(item):
            return display_name, item, "0", len(root_items)
    queue: list[tuple[str, int]] = [(str(root_items[0].get("fid") or ""), 1)]
    while queue:
        fid, depth = queue.pop(0)
        if not fid or depth > 2:
            continue
        sub_items, _ = await _fetch_share_items(client, pwd_id, stoken, fid)
        for sub in sub_items:
            if not _is_dir(sub):
                return display_name, sub, fid, len(root_items)
        for sub in sub_items:
            if sub.get("fid") and depth < 2:
                queue.append((str(sub["fid"]), depth + 1))
    return display_name, None, "0", len(root_items)


@register("pan.quark.cn", "drive-pc.quark.cn", "drive-h.quark.cn")
async def resolve_quark(_client: Any, url: str, headers: dict[str, str]) -> ResolvedLink | None:
    pwd_id, passcode = _extract_share_params(url)
    if not pwd_id:
        # 普通 drive 直链 / 已经解析出的下载地址不再按分享处理，避免二次解析报错
        return None
    quark_cookie = _normalize_cookie(headers.get("X-Quark-Cookie"))
    if not quark_cookie:
        raw_cookie = str(headers.get("Cookie") or "").strip()
        if any(token in raw_cookie for token in ("__pus=", "__kp=", "__puus=", "__kps=")):
            quark_cookie = raw_cookie
    try:
        route_proxy = effective_proxy(None)
        async with _new_client(route_proxy) as qc:
            info = await _fetch_share_token(qc, pwd_id, passcode)
            display_name, file_item, parent_fid, root_count = await _find_first_file(qc, pwd_id, info["stoken"])
            if not display_name and not file_item:
                return ResolvedLink(ok=False, error="夸克分享目录为空或暂不可访问")
            target_name = str((file_item or {}).get("file_name") or display_name or "quark_file")
            if not quark_cookie:
                return ResolvedLink(
                    ok=False,
                    filename=target_name,
                    error=(
                        f"已识别夸克网盘分享《{display_name or target_name}》；"
                        "请到「偏好设置 → 夸克网盘」点击「一键登录夸克」扫码，或在浏览器 Cookie 中启用已登录的浏览器"
                    ),
                )
            if not file_item or not file_item.get("fid"):
                return ResolvedLink(
                    ok=False,
                    filename=target_name,
                    error=f"已识别夸克文件夹《{display_name}》，请粘贴分享链接后在解析面板中展开文件夹并勾选下载",
                )
            file_public = _public_item(file_item, parent_fid)
            resolved = await resolve_files(quark_cookie, url, passcode, [file_public], proxy=route_proxy)
            if not resolved["files"]:
                error = "；".join(resolved["errors"]) or "夸克直链获取失败"
                return ResolvedLink(ok=False, error=error)
            first = resolved["files"][0]
            return ResolvedLink(
                ok=True,
                url=first["url"],
                filename=target_name,
                headers={"Cookie": quark_cookie, "User-Agent": _UA, "Referer": "https://pan.quark.cn/"},
                note="夸克网盘直链（多线程分段，受服务器 Range 支持）",
            )
    except QuarkError as exc:
        return ResolvedLink(ok=False, filename="", error=str(exc))
    except httpx.HTTPError as exc:
        return ResolvedLink(ok=False, error=_network_error("夸克网络请求", exc, route_proxy))
