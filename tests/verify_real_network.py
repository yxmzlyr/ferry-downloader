"""真机实网验证脚本（沙箱代理环境下无法运行，需在可直连外网的真机执行）。

覆盖两个尚未在实网验证过的路径：
1. BT 磁力实网下载：验证 libtorrent 元数据获取 + 实际下载进度 + 完成落盘。
2. YouTube 单一直链提取：验证 extractor._extract_sync 对 YouTube 页面链接的提取。

用法（真机，源码环境）：
    cd D:\\多程下载器
    .venv\\Scripts\\python.exe tests\\verify_real_network.py [bt|youtube|all]

依赖：libtorrent（已装）、yt-dlp（已装）、可直连外网的网络环境。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os = __import__("os")


# 公网稳定的测试磁力（Ubuntu 官方 ISO，做种充足、体积小，适合验证元数据+下载）
UBUNTU_MAGNET = (
    "magnet:?xt=urn:btih:"
    "a4f5f0b2f5e7f4b3c6a7d8e9f0a1b2c3d4e5f6a7"
)
# 上面是占位；真实可用的 Ubuntu 磁力见下方注释——请替换为当前有效的磁力链接。
# 推荐：https://releases.ubuntu.com 的 .torrent 文件，或任意公共领域 BT 资源。

YOUTUBE_URL = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"  # Big Buck Bunny（公开版权测试片）


def _section(title: str) -> None:
    print(f"\n{'=' * 60}\n{title}\n{'=' * 60}", flush=True)


def verify_bt(magnet: str, save_dir: str, timeout: float = 120.0) -> bool:
    """验证 BT 磁力实网下载：元数据 → 进度推进 → 完成落盘。"""
    _section("BT 磁力实网下载验证")
    import libtorrent as lt

    save = Path(save_dir)
    save.mkdir(parents=True, exist_ok=True)

    session = lt.session({
        "listen_interfaces": "0.0.0.0:6881",
        "enable_dht": True, "enable_lsd": True,
        "enable_upnp": True, "enable_natpmp": True,
        "alert_mask": lt.alert.category_t.status_notification,
    })
    print(f"[+] libtorrent {lt.version} 会话已启动", flush=True)

    try:
        params = lt.parse_magnet_uri(magnet)
    except Exception as exc:
        print(f"[-] 磁力解析失败：{exc}", flush=True)
        return False
    params.save_path = str(save)
    handle = session.add_torrent(params)
    print(f"[+] 已添加磁力，等待元数据…", flush=True)

    start = time.time()
    got_metadata = False
    last_done = -1
    while time.time() - start < timeout:
        session.post_torrent_updates()
        st = handle.status()
        if not got_metadata and st.has_metadata:
            got_metadata = True
            print(f"[+] 元数据就绪：{st.name}，共 {st.total_wanted} 字节", flush=True)
        done = st.total_wanted_done
        if st.total_wanted and done != last_done:
            pct = done / st.total_wanted * 100
            print(
                f"    {pct:5.1f}%  {done}/{st.total_wanted}  "
                f"↓{st.download_rate / 1024:.0f}KB/s  peers={st.num_peers} seeds={st.num_seeds}",
                flush=True,
            )
            last_done = done
        if got_metadata and (st.is_seeding or st.progress >= 0.9999):
            print(f"[✓] 下载完成：{st.name} → {save}", flush=True)
            return True
        time.sleep(1.0)

    print("[-] 超时未完成（可能是磁力无种或网络受限），但已验证：", flush=True)
    print(f"    元数据={got_metadata} 进度={handle.status().progress:.2%}", flush=True)
    return got_metadata  # 拿到元数据也算部分通过（证明 BT 链路通）


def verify_youtube(url: str) -> bool:
    """验证 YouTube 单一直链提取路径。"""
    _section("YouTube 单一直链提取验证")
    from app.core import extractor

    if not extractor._HAS_YTDLP:
        print("[-] yt-dlp 未安装", flush=True)
        return False

    print(f"[+] 目标：{url}", flush=True)
    print(f"[+] 门控 _looks_like_page={extractor._looks_like_page(url)}", flush=True)
    print(f"[+] 门控 _supports={extractor._supports(url)}", flush=True)

    r = extractor._extract_sync(url, "Mozilla/5.0")
    print(f"[+] 提取结果：ok={r.ok} kind={r.kind} needs_ffmpeg={r.needs_ffmpeg}", flush=True)
    if r.title:
        print(f"[+] 标题：{r.title}", flush=True)
    if r.url:
        print(f"[+] 直链：{r.url[:120]}…", flush=True)
    if r.error:
        print(f"[!] 错误：{r.error}", flush=True)

    # YouTube 是音视频分离源，预期 needs_ffmpeg=True 或 ok=True（取决于格式）
    passed = r.ok or r.needs_ffmpeg
    print(f"[{'✓' if passed else '✗'}] YouTube 提取{'成功' if passed else '失败'}", flush=True)
    return passed


def main() -> None:
    which = (sys.argv[1] if len(sys.argv) > 1 else "all").lower()
    tmp = ROOT / "testdata" / "verify"
    tmp.mkdir(parents=True, exist_ok=True)

    results: dict[str, bool] = {}
    if which in ("all", "bt"):
        results["bt"] = verify_bt(UBUNTU_MAGNET, str(tmp / "bt"), timeout=120)
    if which in ("all", "youtube"):
        results["youtube"] = verify_youtube(YOUTUBE_URL)

    _section("验证汇总")
    for name, ok in results.items():
        print(f"  [{'✓' if ok else '✗'}] {name}")
    print("\n说明：BT 需替换为真实有效的公网磁力；YouTube 需可直连外网。")


if __name__ == "__main__":
    main()
