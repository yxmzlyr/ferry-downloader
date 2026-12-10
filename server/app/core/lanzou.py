"""蓝奏云解析器：文件页 / 文件夹页 → 真实直链。

纯 Python 实现，不依赖浏览器 / node：
1. 识别链接类型（文件页 / 文件夹页，可带提取密码）；
2. 走蓝奏云自己的 ajax 接口拿到下载节点地址（dom + url）；
3. 若节点回 acw_sc__v2 反爬挑战，用固定算法算出 cookie 后重试；
4. 若回「验证并下载」页，按它的规则再换一次直链。

限制（诚实声明）：蓝奏云节点反爬会不定期变化；若触发人机验证（滑块/验证码）
或新算法，本解析器会返回 ok=False + 可读提示，不会给用户一个假链接。
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from .resolver import ResolvedLink, register

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

# --------------------------------------------------------------------- acw_sc__v2
_ACW_KEY = "3000176000856006061501533003690027800375"
_ACW_BOX = [
    15, 35, 29, 24, 33, 16, 1, 38, 10, 9, 19, 31, 40, 27, 22, 23, 25, 13, 6, 11,
    39, 18, 20, 8, 14, 21, 32, 26, 2, 30, 7, 4, 17, 5, 3, 28, 34, 37, 12, 36,
]


def _unsbox(arg: str) -> str:
    out = [""] * 40
    for index, ch in enumerate(arg):
        out[_ACW_BOX.index(index + 1)] = ch
    return "".join(out)


def _hex_xor(left: str, right: str) -> str:
    result = []
    for i in range(0, min(len(left), len(right)), 2):
        result.append(f"{int(left[i:i + 2], 16) ^ int(right[i:i + 2], 16):02x}")
    return "".join(result)


def acw_sc_v2(arg1: str) -> str:
    """由挑战页的 arg1 算出 acw_sc__v2 cookie 值（纯 Python）。"""
    return _hex_xor(_unsbox(arg1), _ACW_KEY)


# --------------------------------------------------------------------- 解析工具
_ARG1 = re.compile(r"arg1\s*=\s*'([0-9A-Fa-f]{40})'")
_IFRAME = re.compile(r'<iframe[^>]+src="([^"]+)"')
_AJAXDATA = re.compile(r"var\s+ajaxdata\s*=\s*'([^']+)'")
_WPSIGN = re.compile(r"var\s+wp_sign\s*=\s*'([^']+)'")
_VAR = re.compile(r"var\s+(\w+)\s*=\s*'([^']+)'")
_FNAME_TITLE = re.compile(r"<title>([^<]*)</title>")
_FNAME_DIV = re.compile(r'<div class="b"><span>([^<]+)</span></div>')


class _HumanVerify(Exception):
    """走到「验证并下载」人机关卡：纯 HTTP 无法通过，需要真实浏览器执行 JS。"""

    def __init__(self, filename: str = "") -> None:
        self.filename = filename
        super().__init__("human verify required")


def _host_of(url: str) -> str:
    try:
        return urlparse(url).netloc
    except ValueError:
        return ""


def _origin(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


def _password(url: str) -> str:
    """从链接里取提取密码：`…#pwd` 或 `?pwd=…`。"""
    parsed = urlparse(url)
    fragment = (parsed.fragment or "").strip()
    if fragment and not fragment.startswith(("!", "/")):
        return fragment
    return (parse_qs(parsed.query).get("pwd") or [""])[0]


async def _folder_first_file(client, url: str, headers: dict[str, str]) -> dict[str, Any] | None:
    """文件夹页 → 取第一个文件。返回文件 id / 名 / 大小，失败返回 None。"""
    resp = await client.get(url, headers=headers)
    page = resp.text
    fid = re.search(r"'fid':(\d+)", page)
    uid = re.search(r"'uid':'(\d+)'", page)
    puid = re.search(r"'puid':'([^']+)'", page)
    t_name = re.search(r"'t':(\w+)", page)
    k_name = re.search(r"'k':(\w+)", page)
    if not (fid and uid and puid and t_name and k_name):
        return None
    t_val = re.search(rf"var\s+{t_name.group(1)}\s*=\s*'([^']+)'", page)
    k_val = re.search(rf"var\s+{k_name.group(1)}\s*=\s*'([^']+)'", page)
    if not (t_val and k_val):
        return None

    ajax = await client.post(
        f"{_origin(url)}/filemoreajax.php?file={fid.group(1)}",
        headers={**headers, "X-Requested-With": "XMLHttpRequest", "Origin": _origin(url)},
        data={
            "lx": 2, "fid": fid.group(1), "uid": uid.group(1), "puid": puid.group(1),
            "pg": 1, "rep": "0", "t": t_val.group(1), "k": k_val.group(1),
            "up": 1, "vip": "0", "webfoldersign": "",
        },
    )
    try:
        payload = ajax.json()
    except Exception:
        return None
    items = payload.get("text") or []
    if not items:
        return None
    first = items[0]
    return {
        "id": first.get("id"),
        "name": first.get("name_all") or first.get("name") or "",
        "size": first.get("size") or "",
    }


async def _direct_link(client, base_url: str, file_id: str, headers: dict[str, str]) -> tuple[str, str] | None:
    """文件页 → (真实直链, 需要携带的 Cookie)。返回 None 表示解析失败。"""
    origin = _origin(base_url)
    file_page = await client.get(f"{origin}/{file_id}", headers=headers)
    m_name = _FNAME_TITLE.search(file_page.text) or _FNAME_DIV.search(file_page.text)
    fname = ""
    if m_name:
        fname = m_name.group(1).strip()
        if " - 蓝奏云" in fname:
            fname = fname.split(" - 蓝奏云", 1)[0].strip()
    iframe = _IFRAME.search(file_page.text)
    if not iframe:
        return None
    fn_url = origin + iframe.group(1)
    fn = await client.get(fn_url, headers={**headers, "Referer": f"{origin}/{file_id}"})
    fn_text = fn.text

    ajaxdata = _AJAXDATA.search(fn_text)
    sign = _WPSIGN.search(fn_text)
    if not (ajaxdata and sign):
        return None
    # 接口地址有两套：新版是同域相对路径 /ajaxfiles.php?file=…；旧版是 domain1 绝对地址。
    m_ajax = re.search(r"url\s*:\s*'(/[^']*ajaxfile[s]?\.php\?file=\d+)'", fn_text)
    if not m_ajax:
        m_ajax = re.search(r"domain1\s*=\s*'(https?://[^']*ajaxfile[s]?\.php\?file=\d+)'", fn_text)
    if not m_ajax:
        return None
    ajax_url = m_ajax.group(1)
    if ajax_url.startswith("/"):
        ajax_url = origin + ajax_url

    down = await client.post(
        ajax_url,
        headers={**headers, "X-Requested-With": "XMLHttpRequest", "Origin": origin, "Referer": fn_url},
        data={
            "action": "downprocess", "websignkey": ajaxdata.group(1),
            "signs": ajaxdata.group(1), "sign": sign.group(1),
            "websign": "", "kd": 1, "ves": 1,
        },
    )
    try:
        payload = down.json()
    except Exception:
        return None
    dom, part = payload.get("dom"), payload.get("url")
    if not (dom and part):
        return None

    # 直链可能被 acw_sc__v2 挑战拦截：解一次，并把 cookie 贯穿到后续请求与最终下载。
    target = f"{dom}/file/{part}"
    cookie = ""
    resp = await client.get(target, headers={**headers, "Referer": origin})
    arg1 = _ARG1.search(resp.text)
    if arg1:
        cookie = f"acw_sc__v2={acw_sc_v2(arg1.group(1))}"
        resp = await client.get(target, headers={**headers, "Referer": origin, "Cookie": cookie})

    # 「验证并下载」页：需要浏览器人机验证，纯 HTTP 重放 sign 必被拒。
    file_tok = re.search(r"'file':'([^']+)'", resp.text)
    sign_tok = re.search(r"'sign':'([^']+)'", resp.text)
    if file_tok and sign_tok:
        res = await client.post(
            f"{dom}/file/ajax.php",
            headers={**headers, "X-Requested-With": "XMLHttpRequest", "Origin": dom,
                     "Referer": str(resp.url), "Cookie": cookie},
            data={"file": file_tok.group(1), "el": 2, "sign": sign_tok.group(1)},
        )
        try:
            final = res.json().get("url") or ""
        except Exception:
            final = ""
        if final.startswith("http"):
            return final, cookie
        raise _HumanVerify(fname)

    # 已经就是文件流（content-type 非 html）→ 当前地址即直链
    if "html" not in (resp.headers.get("content-type") or "").lower():
        return str(resp.url), cookie
    raise _HumanVerify(fname)


@register(
    "lanzou.com", "lanzouw.com", "lanzoui.com", "lanzous.com",
    "lanzoux.com", "lanzouy.com", "lanzouo.com", "lanzoup.com",
    "lanzouu.com", "lanzoub.com", "lanzouv.com", "lanzoum.com",
    "lanzoun.com", "lanzoue.com", "lanzouf.com", "lanzout.com",
    "lanzouj.com", "lanzouh.com", "lanzoug.com", "lanzouq.com",
    "lanzour.com", "lanzoua.com", "lanzouc.com", "lanzoud.com",
    "lanzouk.com", "lanzoul.com", "ilanzou.com", "lanzn.com", "lanzov.com",
)
async def resolve(client, url: str, headers: dict[str, str]) -> ResolvedLink | None:
    host = _host_of(url)
    if not host:
        return None
    # 密码用 url 的 #fragment 或 ?pwd=，蓝奏云密码不参与直链计算，仅部分接口需要
    pwd = _password(url)

    parsed = urlparse(url)
    path = parsed.path.strip("/")

    file_name = ""
    file_id: str | None = None
    note = ""

    if path.startswith("b0") or path.startswith("b"):
        # 文件夹页：取第一个文件
        info = await _folder_first_file(client, url, headers)
        if info:
            file_id = info["id"]
            file_name = info["name"]
            note = "蓝奏云文件夹（已取第一个文件）"
    else:
        # 文件页
        file_id = path or parsed.path
        file_name = ""

    if not file_id:
        return ResolvedLink(ok=False, error="未能识别蓝奏云链接")

    direct = None
    try:
        direct = await _direct_link(client, url, file_id, headers)
    except _HumanVerify as exc:
        # 走到人机关卡：改走「浏览器下载」兜底路径（保留原始文件页 URL，让浏览器重新解析）
        return ResolvedLink(
            ok=True, kind="browser", url=url, filename=exc.filename or file_name,
            note="蓝奏云需浏览器人机验证，将用系统 Edge 下载",
        )
    if not direct:
        return ResolvedLink(
            ok=False, filename=file_name,
            error="蓝奏云直链解析失败（链接可能已失效）",
        )
    direct_url, cookie = direct

    if not file_name:
        # 直链通常带真实文件名，交给探测层补；这里给个兜底
        file_name = direct_url.rsplit("/", 1)[-1].split("?")[0] or ""

    # 下载时仍需携带 Referer（与蓝奏云源站）和 acw_sc__v2 cookie，否则节点再回挑战页
    extra: dict[str, str] = {"Referer": _origin(url)}
    if cookie:
        extra["Cookie"] = cookie

    return ResolvedLink(
        ok=True, url=direct_url, filename=file_name or "",
        headers=extra, kind="http", note=note,
    )
