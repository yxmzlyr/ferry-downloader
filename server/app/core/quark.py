"""夸克网盘分享链接解析器（pan.quark.cn/s/...）。

流程：
1. 调用夸克公开分享接口获取 stoken 与分享目录/文件详情（无需登录即可识别分享名称与文件列表）；
2. 若用户已配置个人夸克 Cookie，则转存到个人网盘并调用 file/download 获取真实下载直链，
   随后交给 Ferry 多线程分段引擎高速下载；
3. 若未配置 Cookie，则返回包含真实分享名称的清晰提示，引导用户到「偏好设置 → 夸克网盘 Cookie」填入。
"""
from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from .resolver import ResolvedLink, register

_SHARE_ID_RE = re.compile(r"/s/([0-9A-Za-z]+)")
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _extract_share_params(url: str) -> tuple[str | None, str]:
    parsed = urlparse(url)
    m = _SHARE_ID_RE.search(parsed.path)
    pwd_id = m.group(1) if m else None
    qs = parse_qs(parsed.query)
    passcode = str((qs.get("pwd") or qs.get("passcode") or [""])[0]).strip()
    return pwd_id, passcode


async def _fetch_share_detail(
    client: httpx.AsyncClient,
    pwd_id: str,
    stoken: str,
    pdir_fid: str = "0",
) -> list[dict[str, Any]]:
    resp = await client.get(
        "https://drive-h.quark.cn/1/clouddrive/share/sharepage/detail",
        params={
            "pr": "ucpro",
            "fr": "pc",
            "pwd_id": pwd_id,
            "stoken": stoken,
            "pdir_fid": pdir_fid,
            "force": "0",
            "_page": "1",
            "_size": "50",
        },
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") != 0:
        return []
    return list((data.get("data") or {}).get("list") or [])


async def _find_first_file(
    client: httpx.AsyncClient,
    pwd_id: str,
    stoken: str,
) -> tuple[str, dict[str, Any] | None, str, int]:
    """返回 (分享根展示名, 首个可下载文件项, 该文件所在 pdir_fid, 根目录条目数)。"""
    root_items = await _fetch_share_detail(client, pwd_id, stoken, "0")
    if not root_items:
        return "", None, "0", 0

    display_name = str(root_items[0].get("file_name") or "").strip()
    for item in root_items:
        if item.get("file_type") == 1 or item.get("file") is True:
            return display_name, item, "0", len(root_items)

    # 根目录全是文件夹时，向下探两层找第一个可下载文件
    queue: list[tuple[str, int]] = [(str(root_items[0].get("fid") or ""), 1)]
    while queue:
        fid, depth = queue.pop(0)
        if not fid or depth > 2:
            continue
        sub_items = await _fetch_share_detail(client, pwd_id, stoken, fid)
        for sub in sub_items:
            if sub.get("file_type") == 1 or sub.get("file") is True:
                return display_name, sub, fid, len(root_items)
        for sub in sub_items:
            if sub.get("fid") and depth < 2:
                queue.append((str(sub["fid"]), depth + 1))

    return display_name, None, "0", len(root_items)


@register("pan.quark.cn", "quark.cn")
async def resolve_quark(_client: Any, url: str, headers: dict[str, str]) -> ResolvedLink | None:
    pwd_id, passcode = _extract_share_params(url)
    if not pwd_id:
        return ResolvedLink(ok=False, error="无法从夸克链接中识别分享 ID")

    quark_cookie = str(headers.get("X-Quark-Cookie") or "").strip()
    if not quark_cookie:
        raw_cookie = str(headers.get("Cookie") or "").strip()
        if "__pus=" in raw_cookie or "__kp=" in raw_cookie or "__puus=" in raw_cookie:
            quark_cookie = raw_cookie

    base_headers = {"User-Agent": _UA, "Referer": "https://pan.quark.cn/"}
    async with httpx.AsyncClient(trust_env=False, timeout=15.0, headers=base_headers) as qc:
        tok_resp = await qc.post(
            "https://drive-h.quark.cn/1/clouddrive/share/sharepage/token?pr=ucpro&fr=pc",
            json={"pwd_id": pwd_id, "passcode": passcode},
        )
        tok_data = tok_resp.json()
        if tok_data.get("code") != 0:
            msg = str(tok_data.get("message") or "分享已失效或需要提取码（可在链接后加 ?pwd=提取码）")
            return ResolvedLink(ok=False, error=f"夸克分享解析失败：{msg}")

        stoken = str((tok_data.get("data") or {}).get("stoken") or "")
        if not stoken:
            return ResolvedLink(ok=False, error="夸克分享未返回有效访问令牌（stoken）")

        display_name, file_item, parent_fid, root_count = await _find_first_file(qc, pwd_id, stoken)
        if not display_name and not file_item:
            return ResolvedLink(ok=False, error="夸克分享目录为空或暂不可访问")

        target_name = str((file_item or {}).get("file_name") or display_name or "quark_file")
        count_hint = f"（共 {root_count} 项）" if root_count > 1 else ""

        if not quark_cookie:
            return ResolvedLink(
                ok=False,
                filename=target_name,
                error=(
                    f"已识别夸克网盘分享《{display_name or target_name}》{count_hint}；"
                    "获取下载直链需要您自己的夸克登录态，请到「偏好设置 → 夸克网盘 Cookie」填入 pan.quark.cn 的 Cookie 后重试"
                ),
            )

        if not file_item or not file_item.get("fid"):
            return ResolvedLink(
                ok=False,
                filename=target_name,
                error=f"已识别夸克文件夹《{display_name}》，但前两层目录内未找到可直接下载的单文件",
            )

        auth_headers = {**base_headers, "Cookie": quark_cookie}
        save_resp = await qc.post(
            "https://drive-pc.quark.cn/1/clouddrive/share/sharepage/save?pr=ucpro&fr=pc",
            headers=auth_headers,
            json={
                "fid_list": [file_item["fid"]],
                "fid_token_list": [file_item.get("share_fid_token") or ""],
                "to_pdir_fid": "0",
                "pwd_id": pwd_id,
                "stoken": stoken,
                "pdir_fid": parent_fid,
                "scene": "link",
            },
        )
        save_data = save_resp.json()
        if save_data.get("code") != 0:
            msg = str(save_data.get("message") or "Cookie 已失效或网盘空间不足")
            return ResolvedLink(ok=False, error=f"夸克转存获取直链失败：{msg}")

        task_id = str((save_data.get("data") or {}).get("task_id") or "")
        saved_fid = ""
        if task_id:
            for retry_idx in range(10):
                await asyncio.sleep(0.5)
                task_resp = await qc.get(
                    "https://drive-pc.quark.cn/1/clouddrive/task",
                    headers=auth_headers,
                    params={"pr": "ucpro", "fr": "pc", "task_id": task_id, "retry_index": str(retry_idx)},
                )
                task_data = task_resp.json()
                tdata = task_data.get("data") or {}
                if tdata.get("status") == 2:
                    fids = ((tdata.get("save_as") or {}).get("save_as_top_fids")) or []
                    if fids:
                        saved_fid = str(fids[0])
                    break
        if not saved_fid:
            return ResolvedLink(ok=False, error="夸克转存任务超时，请稍后重试")

        dl_resp = await qc.post(
            "https://drive-pc.quark.cn/1/clouddrive/file/download?pr=ucpro&fr=pc",
            headers=auth_headers,
            json={"fids": [saved_fid]},
        )
        dl_data = dl_resp.json()
        if dl_data.get("code") != 0:
            msg = str(dl_data.get("message") or "获取下载直链失败")
            return ResolvedLink(ok=False, error=f"夸克直链获取失败：{msg}")

        dl_list = dl_data.get("data") or []
        dl_url = str((dl_list[0] or {}).get("download_url") or "") if dl_list else ""
        if not dl_url:
            return ResolvedLink(ok=False, error="夸克接口未返回有效 download_url")

        return ResolvedLink(
            ok=True,
            url=dl_url,
            filename=target_name,
            headers={"Cookie": quark_cookie, "User-Agent": _UA, "Referer": "https://pan.quark.cn/"},
            note="夸克网盘直链（支持多线程分段下载）",
        )
