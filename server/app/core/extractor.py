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
import socket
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
_PAGE_HINTS = (
    "watch", "video", "play", "/v/", "/ep",
    "bilibili.com", "b23.tv",
    "youtu.be", "youtube.com",
    "douyin.com", "iesdouyin.com", "v.douyin.com",
    "kuaishou.com", "xiaohongshu.com", "xhslink.com",
    "tiktok.com", "weibo.com", "x.com", "twitter.com", "instagram.com",
)
_YOUTUBE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com", "music.youtube.com")
_AUTH_ERROR_MARKERS = (
    "sign in",
    "confirm you",
    "not a bot",
    "age-restricted",
    "members-only",
    "login",
    "cookies",
    "private video",
)
_EXTRACT_TIMEOUT = 25.0  # 提取超时上限：宁可回退为直链，也不能让创建任务卡死
_EXTRACT_CACHE_TTL = 300.0
_EXTRACT_CACHE: dict[tuple[str, str, str, str, bool], tuple[float, "Extraction"]] = {}


_LOCAL_PROXY_CANDIDATES: tuple[tuple[int, str], ...] = (
    (7897, "http"),
    (7890, "http"),
    (10809, "http"),
    (7891, "http"),
    (2080, "http"),
    (10808, "socks5"),
    (1080, "socks5"),
    (1081, "socks5"),
)


def detect_local_proxy() -> dict[str, str | None]:
    """自动识别本机代理：优先读取 Windows 系统代理，其次探测常见本地代理端口。"""
    try:
        proxies = urllib.request.getproxies()
        sys_proxy = proxies.get("https") or proxies.get("http")
        if sys_proxy:
            return {"proxy": sys_proxy, "source": "system"}
    except Exception:
        pass
    for port, scheme in _LOCAL_PROXY_CANDIDATES:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.08):
                return {"proxy": f"{scheme}://127.0.0.1:{port}", "source": "local_port"}
        except OSError:
            continue
    return {"proxy": None, "source": "none"}


def _effective_proxy(proxy: str | None) -> str | None:
    """用户未显式配置代理时，自动识别 Windows 系统代理或本地代理端口。"""
    text = str(proxy or "").strip()
    if text:
        return text
    return detect_local_proxy().get("proxy")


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
    thumbnail: str = ""
    duration: float = 0.0
    uploader: str = ""
    qualities: list[int] = field(default_factory=list)
    is_youtube: bool = False
    used_guest: bool = False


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


def _is_youtube(url: str) -> bool:
    try:
        host = urlparse(url).netloc.lower().split(":")[0]
    except ValueError:
        return False
    return any(host == h or host.endswith(f".{h}") for h in _YOUTUBE_HOSTS)


def _needs_auth_error(msg: str) -> bool:
    lowered = (msg or "").lower()
    return any(marker in lowered for marker in _AUTH_ERROR_MARKERS)


def _apply_browser_cookies(opts: dict[str, Any], browser: str | None) -> None:
    """把浏览器登录态 Cookie 交给 yt-dlp。失败静默忽略（浏览器可能正在运行、
    数据库被锁，或该浏览器不存在），绝不影响普通下载。"""
    if not browser:
        return
    try:
        opts["cookiesfrombrowser"] = (browser,)
    except Exception:  # pragma: no cover - 仅在浏览器锁库等异常时触发
        return


def _apply_cookies(opts: dict[str, Any], cookies_browser: str | None, cookie_file: str | None) -> bool:
    """优先使用本地 Netscape cookies.txt，其次使用浏览器 Cookie。"""
    if cookie_file:
        p = Path(cookie_file).expanduser()
        if p.is_file():
            opts["cookiefile"] = str(p)
            return True
    if cookies_browser:
        _apply_browser_cookies(opts, cookies_browser)
        return "cookiesfrombrowser" in opts
    return False


def _apply_youtube_guest(opts: dict[str, Any]) -> None:
    """YouTube 免登录策略：使用 yt-dlp 原生默认访客客户端链（不强行覆盖 android_vr/ios 以免触发 403）。"""
    return


def _apply_youtube_fallback_clients(opts: dict[str, Any]) -> None:
    """仅当默认客户端报 403/风控且未配置 Cookie 时，回退到备用客户端。"""
    existing = dict(opts.get("extractor_args") or {})
    yt_args = dict(existing.get("youtube") or {})
    yt_args["player_client"] = ["tv_embedded", "web_safari", "web"]
    existing["youtube"] = yt_args
    opts["extractor_args"] = existing


def _quality_format(quality: str | None) -> tuple[str, str | None]:
    q = (quality or "best").strip().lower()
    if q == "audio":
        return "ba[ext=m4a]/ba/b", None
    if q in ("2160", "1440", "1080", "720", "480"):
        return f"bv*[height<={q}]+ba/b[height<={q}]/b", "mp4"
    return "bv*+ba/b", "mp4"


def _extract_qualities(formats: list[dict[str, Any]]) -> list[int]:
    tiers = (2160, 1440, 1080, 720, 480)
    found: set[int] = set()
    for f in formats:
        if f.get("vcodec") in (None, "none"):
            continue
        h = int(f.get("height") or 0)
        if h >= 2100:
            found.add(2160)
        elif h >= 1400:
            found.add(1440)
        elif h >= 1000:
            found.add(1080)
        elif h >= 680:
            found.add(720)
        elif h >= 440:
            found.add(480)
    return [t for t in tiers if t in found]


def _extract_sync(
    url: str,
    user_agent: str,
    cookies_browser: str | None = None,
    proxy: str | None = None,
    cookie_file: str | None = None,
    youtube_guest: bool = True,
) -> Extraction:
    """在线程池里跑：解析页面，取标题 + 元数据 + 单一直链或分离流标记。"""
    is_yt = _is_youtube(url)
    use_guest = bool(is_yt and youtube_guest)
    has_cookie_cfg = bool((cookie_file and Path(cookie_file).expanduser().is_file()) or cookies_browser)

    def _build_opts(*, guest_yt: bool, with_cookies: bool) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": True,
            "socket_timeout": 20,
        }
        if user_agent and not is_yt:
            opts["http_headers"] = {"User-Agent": user_agent}
        eff_proxy = _effective_proxy(proxy)
        if eff_proxy:
            opts["proxy"] = eff_proxy
        if guest_yt:
            _apply_youtube_guest(opts)
        if with_cookies:
            _apply_cookies(opts, cookies_browser, cookie_file)
        return opts

    opts = _build_opts(guest_yt=use_guest, with_cookies=not use_guest)
    used_guest = use_guest
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        if use_guest and has_cookie_cfg and _needs_auth_error(str(exc)):
            used_guest = False
            retry_opts = _build_opts(guest_yt=False, with_cookies=True)
            try:
                with yt_dlp.YoutubeDL(retry_opts) as ydl:
                    info = ydl.extract_info(url, download=False)
            except Exception as exc2:
                return Extraction(ok=False, is_youtube=is_yt, error=f"{type(exc2).__name__}: {exc2}")
        else:
            return Extraction(ok=False, is_youtube=is_yt, error=f"{type(exc).__name__}: {exc}")

    if not info:
        return Extraction(ok=False, is_youtube=is_yt, error="未提取到任何媒体信息")

    # 播放列表只取第一项的信息会被 noplaylist 挡住，这里兜底
    if info.get("_type") == "playlist":
        entries = info.get("entries") or []
        if not entries:
            return Extraction(ok=False, error="播放列表为空")
        info = entries[0]

    title = (info.get("title") or "").strip()
    thumbnail = str(info.get("thumbnail") or "").strip()
    duration = float(info.get("duration") or 0)
    uploader = str(info.get("uploader") or info.get("channel") or "").strip()
    formats = [f for f in (info.get("formats") or []) if f.get("url")]
    qualities = _extract_qualities(formats)
    direct_url = info.get("url") or ""

    # YouTube 链接在有 ffmpeg 时一律走 VideoTask（yt-dlp 内部下载 + 合并），
    # 避免把 android_vr/ios 客户端绑定的 googlevideo.com 直链交给 httpx 探测导致 HTTP 403。
    if is_yt and _FFMPEG:
        return Extraction(
            ok=False,
            title=title,
            needs_ffmpeg=True,
            thumbnail=thumbnail,
            duration=duration,
            uploader=uploader,
            qualities=qualities,
            is_youtube=True,
            used_guest=used_guest,
            error="YouTube 视频将通过内置引擎下载并合并",
        )

    # 单一直链没拿到时，尝试从 formats 里挑一个「音视频合一、可直接下载」的；
    # 若存在更高清的分离视频流且本机有 ffmpeg，则交给 VideoTask 走高画质合并。
    if not direct_url:
        combined = [
            f for f in formats
            if f.get("acodec") not in (None, "none") and f.get("vcodec") not in (None, "none")
        ]
        video_only = [
            f for f in formats
            if f.get("vcodec") not in (None, "none") and f.get("acodec") in (None, "none")
        ]
        max_comb_h = max((int(f.get("height") or 0) for f in combined), default=0)
        max_vid_h = max((int(f.get("height") or 0) for f in video_only), default=0)
        if combined and not (video_only and max_vid_h > max_comb_h and _FFMPEG):
            combined.sort(key=lambda f: int(f.get("height") or 0), reverse=True)
            direct_url = combined[0].get("url") or ""
        else:
            return Extraction(
                ok=False,
                title=title,
                needs_ffmpeg=True,
                thumbnail=thumbnail,
                duration=duration,
                uploader=uploader,
                qualities=qualities,
                is_youtube=is_yt,
                used_guest=used_guest,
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
        thumbnail=thumbnail,
        duration=duration,
        uploader=uploader,
        qualities=qualities,
        is_youtube=is_yt,
        used_guest=used_guest,
    )


async def try_extract(
    url: str,
    user_agent: str = "",
    cookies_browser: str | None = None,
    proxy: str | None = None,
    cookie_file: str | None = None,
    youtube_guest: bool = True,
) -> Extraction:
    """入口：判断是否值得提取 → 命中缓存秒返回 / 线程池里跑 → 失败回退。

    返回 ok=False 时调用方应把 url 当作普通直链继续处理。
    """
    eff_proxy = _effective_proxy(proxy)
    key = (url.strip(), cookies_browser or "", eff_proxy or "", cookie_file or "", bool(youtube_guest))
    now = time.monotonic()
    cached = _EXTRACT_CACHE.get(key)
    if cached and (now - cached[0]) < _EXTRACT_CACHE_TTL:
        return cached[1]

    from .douyin import extract_douyin, is_douyin

    if is_douyin(url):
        dy = await extract_douyin(url)
        if dy.get("ok"):
            res = Extraction(
                ok=True,
                url=str(dy["url"]),
                filename=str(dy.get("filename") or "douyin.mp4"),
                headers=dict(dy.get("headers") or {}),
                kind="http",
                title=str(dy.get("title") or ""),
                thumbnail=str(dy.get("thumbnail") or ""),
                duration=float(dy.get("duration") or 0),
                uploader=str(dy.get("uploader") or ""),
            )
            if len(_EXTRACT_CACHE) >= 64:
                _EXTRACT_CACHE.clear()
            _EXTRACT_CACHE[key] = (now, res)
            return res
        return Extraction(ok=False, error=str(dy.get("error") or "抖音视频解析失败"))

    if not _HAS_YTDLP:
        return Extraction(ok=False)
    if not _looks_like_page(url):
        return Extraction(ok=False)
    if not _supports(url):
        return Extraction(ok=False)

    try:
        res = await asyncio.wait_for(
            asyncio.to_thread(_extract_sync, url, user_agent, cookies_browser, eff_proxy, cookie_file, youtube_guest),
            timeout=_EXTRACT_TIMEOUT,
        )
        if res.ok or res.needs_ffmpeg:
            if len(_EXTRACT_CACHE) >= 64:
                _EXTRACT_CACHE.clear()
            _EXTRACT_CACHE[key] = (now, res)
        return res
    except asyncio.TimeoutError:
        return Extraction(ok=False, is_youtube=_is_youtube(url), error="视频页面解析超时，请检查代理或网络连接")
    except Exception as exc:  # noqa: BLE001 - 提取失败一律回退
        return Extraction(ok=False, is_youtube=_is_youtube(url), error=str(exc) or type(exc).__name__)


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
    cookie_file: str | None = None,
    youtube_guest: bool = True,
    quality: str | None = None,
) -> DownloadResult:
    """在线程里跑 yt-dlp 的完整下载（含并发分片 + 抗限速分块 + ffmpeg 合并 + 画质选择）。"""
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
    fmt, merge_fmt = _quality_format(quality)
    is_audio = (quality or "").strip().lower() == "audio"

    is_yt = _is_youtube(url)
    use_guest = bool(is_yt and youtube_guest)
    has_cookie_cfg = bool((cookie_file and Path(cookie_file).expanduser().is_file()) or cookies_browser)

    def _build_dl_opts(*, guest_yt: bool, with_cookies: bool, fallback_clients: bool = False) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "format": fmt,
            "outtmpl": outtmpl,
            "ffmpeg_location": _FFMPEG,
            "progress_hooks": [hook],
            "noprogress": True,
            "socket_timeout": 25,
            # 提速关键：并发拉取 HLS/DASH 分片 + 10MB HTTP 分块绕过单流限速
            "concurrent_fragment_downloads": frag_conns,
            "buffersize": 1024 * 1024,
            "retries": 10,
            "fragment_retries": 10,
            "file_access_retries": 5,
            "continuedl": True,
        }
        if not fallback_clients:
            opts["http_chunk_size"] = 10 * 1024 * 1024
        if merge_fmt:
            opts["merge_output_format"] = merge_fmt
        # YouTube 下载时不要用桌面浏览器 UA 覆盖 yt-dlp 对应客户端的原生请求头，否则易触发 403
        if user_agent and not is_yt:
            opts["http_headers"] = {"User-Agent": user_agent}
        eff_proxy = _effective_proxy(proxy)
        if eff_proxy:
            opts["proxy"] = eff_proxy
        if guest_yt:
            _apply_youtube_guest(opts)
        if fallback_clients:
            _apply_youtube_fallback_clients(opts)
        if with_cookies:
            _apply_cookies(opts, cookies_browser, cookie_file)
        return opts

    # 记录目录里已有的文件，下载完成后用「新增文件」定位产物（合并/封装阶段可能产生临时文件）
    before = set(os.listdir(directory))

    opts = _build_dl_opts(guest_yt=use_guest, with_cookies=not use_guest)

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.add_default_info_extractors()
            info = ydl.extract_info(url, download=True)
            if cancel():
                raise _Cancelled()
    except _Cancelled:
        return DownloadResult(ok=False, error="已取消")
    except Exception as exc:  # noqa: BLE001
        err_text = str(exc) or type(exc).__name__
        if use_guest and (_needs_auth_error(err_text) or "403" in err_text):
            if has_cookie_cfg:
                retry_opts = _build_dl_opts(guest_yt=False, with_cookies=True)
            else:
                retry_opts = _build_dl_opts(guest_yt=False, with_cookies=False, fallback_clients=True)
            try:
                with yt_dlp.YoutubeDL(retry_opts) as ydl:
                    ydl.add_default_info_extractors()
                    info = ydl.extract_info(url, download=True)
                    if cancel():
                        raise _Cancelled()
            except _Cancelled:
                return DownloadResult(ok=False, error="已取消")
            except Exception as exc2:  # noqa: BLE001
                msg = str(exc2) or type(exc2).__name__
                return DownloadResult(ok=False, error=msg[:300])
        else:
            return DownloadResult(ok=False, error=err_text[:300])

    # 定位产物：优先新增的媒体文件（排除 .part / .ytdl / 临时分片）
    after = set(os.listdir(directory))
    ignored_exts = (".part", ".ytdl", ".tmp", ".frag", ".m4s") if is_audio else (".part", ".ytdl", ".tmp", ".frag", ".m4s", ".m4a")
    new_files = [
        f for f in (after - before)
        if not f.endswith(ignored_exts)
    ]
    if filename and not filename.endswith((".mp4", ".mkv", ".webm", ".flv", ".ts", ".mov", ".mp3", ".m4a", ".opus")):
        default_ext = ((info or {}).get("ext") or ("m4a" if is_audio else "mp4")).lstrip(".")
        filename = f"{filename}.{default_ext}"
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
    cookie_file: str | None = None,
    youtube_guest: bool = True,
    quality: str | None = None,
) -> asyncio.Future:
    """把 yt-dlp 下载丢进线程池，返回一个可 await 的 Future。"""
    return asyncio.get_event_loop().run_in_executor(
        None,
        _download_sync,
        url,
        directory,
        filename,
        user_agent,
        progress,
        cancel,
        cookies_browser,
        proxy,
        connections,
        cookie_file,
        youtube_guest,
        quality,
    )
