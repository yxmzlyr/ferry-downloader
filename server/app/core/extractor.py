"""视频页面链接提取与下载：借 yt-dlp 把「页面链接」解析成「真实媒体地址」。

设计原则（克制、可回退）：
- 只对「像视频页面」的链接触发 yt-dlp，绝不让普通直链被它拖慢或误伤；
- 提取是同步 + 网络 + 解析的重活，全部放进线程池，避免阻塞事件循环；
- 提取失败一律静默回退，把链接交给原有的 http/hls 直链引擎；
- 提取成功且拿到单一直链时，把真实 URL + 标题 + 请求头交给现有引擎复用
  （分段下载 / 断点续传 / 限速 / 校验全都继承）。

分离流（如 B 站的 m4s 音视频分离）则交给 yt-dlp 内部完成「下载 + ffmpeg 合并」，
由 `download()` 在线程里跑，通过进度回调把字节数/百分比传回任务层。
"""
from __future__ import annotations

import asyncio
import inspect
import os
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

try:  # yt-dlp 是可选依赖，缺失时本模块整体降级为「不提取」
    import yt_dlp
    _HAS_YTDLP = True
except Exception:  # pragma: no cover - 缺依赖时静默禁用
    _HAS_YTDLP = False

try:
    import imageio_ffmpeg
    _FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    _FFMPEG = None

# 只在这些协议/站点形态下才值得尝试页面提取；纯直链直接跳过
_PAGE_HINTS = ("watch", "video", "play", "/v/", "bilibili.com/video", "youtu.be", "youtube.com", "/ep")
_EXTRACT_TIMEOUT = 25.0  # 提取超时上限：宁可回退为直链，也不能让创建任务卡死
_EXTRACT_CACHE_TTL = 300.0
_EXTRACT_CACHE: dict[tuple[str, str, str], tuple[float, "Extraction"]] = {}


def _effective_proxy(proxy: str | None) -> str | None:
    """用户未显式配置代理时，自动复用 Windows 系统代理（如 Clash/v2rayN）。"""
    text = str(proxy or "").strip()
    if text:
        return text
    try:
        proxies = urllib.request.getproxies()
        return proxies.get("https") or proxies.get("http") or None
    except Exception:
        return None


@dataclass
class Extraction:
    """提取结果。ok=False 表示回退，调用方按普通直链处理。"""
    ok: bool
    url: str = ""
    filename: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    kind: str = "http"          # http / hls
    title: str = ""
    error: str = ""
    needs_ffmpeg: bool = False  # 分离流且本机无 ffmpeg 时的提示


def _looks_like_page(url: str) -> bool:
    """启发式判断链接是否可能是「视频页面」而非「媒体直链」。

    直链通常以 .mp4/.m3u8/.ts/.mkv 等媒体扩展名结尾；页面链接则不然。
    这一层过滤避免对每个直链都白跑一次 yt-dlp。
    """
    try:
        path = urlparse(url).path.lower()
    except ValueError:
        return False
    media_exts = (".mp4", ".m3u8", ".m3u", ".ts", ".mkv", ".webm", ".flv", ".mov",
                  ".mp3", ".m4a", ".aac", ".zip", ".rar", ".7z", ".exe", ".pdf")
    if path.endswith(media_exts):
        return False
    lowered = url.lower()
    return any(hint in lowered for hint in _PAGE_HINTS)


def _supports(url: str) -> bool:
    """yt-dlp 是否认识这个站点。不认识就不必尝试。

    YoutubeDL.suitable 只认「通用提取器」，对 B 站这类专属提取器会漏判；
    这里改为：是否存在匹配的提取器类，且不在 yt-dlp 的通用回退列表里。
    """
    if not _HAS_YTDLP:
        return False
    try:
        from yt_dlp.extractor import gen_extractor_classes

        for klass in gen_extractor_classes():
            if klass.suitable(url) and klass.IE_NAME != "generic":
                return True
        return False
    except Exception:
        # 兜底：宁可让 _extract_sync 内部报错回退，也不在这里误判
        return _looks_like_page(url)


def _apply_browser_cookies(opts: dict[str, Any], browser: str | None) -> None:
    """把浏览器登录态 Cookie 交给 yt-dlp。失败静默忽略（浏览器可能正在运行、
    数据库被锁，或该浏览器不存在），绝不影响普通下载。"""
    if not browser:
        return
    try:
        opts["cookiesfrombrowser"] = (browser,)
    except Exception:  # pragma: no cover - 仅在浏览器锁库等异常时触发
        return


def _extract_sync(url: str, user_agent: str, cookies_browser: str | None = None, proxy: str | None = None) -> Extraction:
    """在线程池里跑：解析页面，取标题 + 单一直链 + 所需请求头。"""
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        # 不传 format：让 yt-dlp 返回原始 info dict（含 formats 列表），
        # 我们自己判断能否拿到单一直链。传 format 会在 B 站这类 DASH 源上
        # 触发「格式不可用」报错，反而拿不到任何信息。
        "socket_timeout": 20,
    }
    if user_agent:
        opts["http_headers"] = {"User-Agent": user_agent}
    eff_proxy = _effective_proxy(proxy)
    if eff_proxy:
        opts["proxy"] = eff_proxy
    _apply_browser_cookies(opts, cookies_browser)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        return Extraction(ok=False, error=f"{type(exc).__name__}: {exc}")

    if not info:
        return Extraction(ok=False, error="未提取到任何媒体信息")

    # 播放列表只取第一项的信息会被 noplaylist 挡住，这里兜底
    if info.get("_type") == "playlist":
        entries = info.get("entries") or []
        if not entries:
            return Extraction(ok=False, error="播放列表为空")
        info = entries[0]

    title = (info.get("title") or "").strip()
    direct_url = info.get("url") or ""

    # 单一直链没拿到时，尝试从 formats 里挑一个「音视频合一、可直接下载」的。
    # 关键：B 站这类源会把音频(m4a)与视频(mp4)分离成不同格式，必须选
    # acodec 与 vcodec 都非空的格式，否则会下到「只有声音没画面」或反之。
    if not direct_url:
        formats = [f for f in (info.get("formats") or []) if f.get("url")]
        combined = [
            f for f in formats
            if f.get("acodec") not in (None, "none") and f.get("vcodec") not in (None, "none")
        ]
        if combined:
            chosen = combined[0]
            direct_url = chosen.get("url") or ""
        else:
            # 要么没有带 url 的格式，要么音视频被拆开了：都需要 ffmpeg 合并
            return Extraction(
                ok=False, title=title, needs_ffmpeg=True,
                error="该源音视频分离，需要 ffmpeg 才能合并；请安装 ffmpeg 后重试",
            )

    protocol = (info.get("protocol") or "").lower()

    if not direct_url or not direct_url.lower().startswith(("http://", "https://")):
        return Extraction(ok=False, title=title, error="未能解析出可下载的媒体地址")

    # 判断最终是直链还是 HLS
    kind = "hls" if protocol in ("m3u8", "m3u8_native") or direct_url.lower().endswith((".m3u8", ".m3u")) else "http"

    # 合成一个干净的文件名（标题 + 扩展名）
    ext = info.get("ext") or ""
    filename = title
    if ext and not filename.lower().endswith(f".{ext}"):
        filename = f"{filename}.{ext}"

    return Extraction(
        ok=True,
        url=direct_url,
        filename=filename,
        headers=dict(info.get("http_headers") or {}),
        kind=kind,
        title=title,
    )


async def try_extract(url: str, user_agent: str = "", cookies_browser: str | None = None, proxy: str | None = None) -> Extraction:
    """入口：判断是否值得提取 → 命中缓存秒返回 / 线程池里跑 → 失败回退。

    返回 ok=False 时调用方应把 url 当作普通直链继续处理。
    """
    if not _HAS_YTDLP:
        return Extraction(ok=False)
    if not _looks_like_page(url):
        return Extraction(ok=False)
    if not _supports(url):
        return Extraction(ok=False)

    eff_proxy = _effective_proxy(proxy)
    key = (url.strip(), cookies_browser or "", eff_proxy or "")
    now = time.monotonic()
    cached = _EXTRACT_CACHE.get(key)
    if cached and (now - cached[0]) < _EXTRACT_CACHE_TTL:
        return cached[1]

    try:
        res = await asyncio.wait_for(
            asyncio.to_thread(_extract_sync, url, user_agent, cookies_browser, eff_proxy),
            timeout=_EXTRACT_TIMEOUT,
        )
        if res.ok or res.needs_ffmpeg:
            if len(_EXTRACT_CACHE) >= 64:
                _EXTRACT_CACHE.clear()
            _EXTRACT_CACHE[key] = (now, res)
        return res
    except (asyncio.TimeoutError, Exception):  # noqa: BLE001 - 提取失败一律回退
        return Extraction(ok=False)


@dataclass
class DownloadResult:
    ok: bool
    final_path: Path | None = None
    total: int = 0
    error: str = ""


def _download_sync(
    url: str,
    directory: str,
    filename: str | None,
    user_agent: str,
    progress: Callable[..., None],
    cancel: Callable[[], bool],
    cookies_browser: str | None = None,
    proxy: str | None = None,
    connections: int = 8,
) -> DownloadResult:
    """在线程里跑 yt-dlp 的完整下载（含并发分片 + 抗限速分块 + ffmpeg 合并）。"""
    if not _HAS_YTDLP:
        return DownloadResult(ok=False, error="yt-dlp 未安装")
    if not _FFMPEG:
        return DownloadResult(ok=False, error="缺少 ffmpeg，无法合并音视频")

    outtmpl = os.path.join(directory, "%(title).120s.%(ext)s")

    class _Cancelled(Exception):
        """任务暂停/取消时由 progress hook 抛出，立即中断 yt-dlp 下载。"""

    try:
        param_count = len(inspect.signature(progress).parameters)
        accepts_speed = param_count >= 3 or any(
            p.kind in (inspect.Parameter.VAR_POSITIONAL,)
            for p in inspect.signature(progress).parameters.values()
        )
    except (TypeError, ValueError):
        accepts_speed = False

    def _emit_progress(downloaded: int, total: int, speed: int) -> None:
        if accepts_speed:
            progress(downloaded, total, speed)
        else:
            progress(downloaded, total)

    stream_state = {"completed": 0, "cur": 0}

    def hook(d: dict[str, Any]) -> None:
        # 秒停：进度回调里一旦发现取消信号就抛异常，yt-dlp 会当场中断
        if cancel():
            raise _Cancelled()
        status = d.get("status")
        if status == "downloading":
            cur_dl = int(d.get("downloaded_bytes") or 0)
            stream_state["cur"] = cur_dl
            stream_total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
            if not stream_total:
                frag_cnt = int(d.get("fragment_count") or 0)
                frag_idx = max(int(d.get("fragment_index") or 1), 1)
                if frag_cnt > 0 and cur_dl > 0:
                    stream_total = int(cur_dl * frag_cnt / frag_idx)
            total = (stream_state["completed"] + stream_total) if stream_total > 0 else 0
            speed = int(d.get("speed") or 0)
            _emit_progress(stream_state["completed"] + cur_dl, total, speed)
        elif status == "finished":
            finished_bytes = int(d.get("total_bytes") or d.get("downloaded_bytes") or stream_state["cur"] or 0)
            stream_state["completed"] += finished_bytes
            stream_state["cur"] = 0
            _emit_progress(stream_state["completed"], stream_state["completed"], 0)

    frag_conns = max(4, min(int(connections or 8), 16))
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        # bv*+ba/b：优先 best video + best audio（音视频分离源），单一直链源回退 b
        "format": "bv*+ba/b",
        "outtmpl": outtmpl,
        "ffmpeg_location": _FFMPEG,
        "progress_hooks": [hook],
        "noprogress": True,
        "socket_timeout": 25,
        # 提速关键：并发拉取 HLS/DASH 分片 + 10MB HTTP 分块绕过单流限速
        "concurrent_fragment_downloads": frag_conns,
        "http_chunk_size": 10 * 1024 * 1024,
        "buffersize": 1024 * 1024,
        "retries": 10,
        "fragment_retries": 10,
        "file_access_retries": 5,
        "continuedl": True,
        "merge_output_format": "mp4",
    }
    if user_agent:
        opts["http_headers"] = {"User-Agent": user_agent}
    eff_proxy = _effective_proxy(proxy)
    if eff_proxy:
        opts["proxy"] = eff_proxy
    _apply_browser_cookies(opts, cookies_browser)

    # 记录目录里已有的文件，下载完成后用「新增文件」定位产物（合并/封装阶段可能产生临时文件）
    before = set(os.listdir(directory))

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.add_default_info_extractors()
            info = ydl.extract_info(url, download=True)
            if cancel():
                raise _Cancelled()
    except _Cancelled:
        return DownloadResult(ok=False, error="已取消")
    except Exception as exc:  # noqa: BLE001
        msg = str(exc) or type(exc).__name__
        return DownloadResult(ok=False, error=msg[:300])

    # 定位产物：优先新增的媒体文件（排除 .part / .ytdl / 临时分片）
    after = set(os.listdir(directory))
    new_files = [
        f for f in (after - before)
        if not f.endswith((".part", ".ytdl", ".tmp", ".frag", ".m4s", ".m4a"))
    ]
    if filename and not filename.endswith((".mp4", ".mkv", ".webm", ".flv", ".ts", ".mov", ".mp3", ".m4a")):
        filename = f"{filename}.mp4"
    # 用 info 的标题/扩展名精确定位；退而求其次用新增文件
    ext = (info or {}).get("ext") or ""
    title = (info or {}).get("title") or ""
    candidates = []
    if title and ext:
        candidates.append(Path(directory) / f"{title[:120]}.{ext}")
    for name in new_files:
        candidates.append(Path(directory) / name)

    final = None
    for cand in candidates:
        if cand.exists() and cand.stat().st_size > 0:
            final = cand
            break
    if final is None:
        # 兜底：找目录里最新的非临时文件
        latest = None
        for name in after:
            if name.endswith((".part", ".ytdl", ".tmp", ".frag")):
                continue
            p = Path(directory) / name
            if p.is_file() and (latest is None or p.stat().st_mtime > latest.stat().st_mtime):
                latest = p
        final = latest

    if final is None:
        return DownloadResult(ok=False, error="下载完成但未找到产物文件")

    # 用户指定了文件名时，重命名产物
    if filename:
        target = Path(directory) / filename
        if final != target:
            try:
                final.rename(target)
                final = target
            except OSError:
                pass

    return DownloadResult(ok=True, final_path=final, total=final.stat().st_size)


def download(
    url: str,
    directory: str,
    filename: str | None,
    user_agent: str,
    progress: Callable[..., None],
    cancel: Callable[[], bool],
    cookies_browser: str | None = None,
    proxy: str | None = None,
    connections: int = 8,
) -> asyncio.Future:
    """把 yt-dlp 下载丢进线程池，返回一个可 await 的 Future。"""
    return asyncio.get_event_loop().run_in_executor(
        None,
        _download_sync, url, directory, filename, user_agent, progress, cancel, cookies_browser, proxy, connections,
    )
