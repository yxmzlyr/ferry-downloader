"""BitTorrent 会话管理：一个进程共用一套 session，任务只持有 handle。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

lt = None  # 懒加载：见 _libtorrent()


def _libtorrent():
    """按需加载 libtorrent（导入约半秒），避免拖慢软件启动。"""
    global lt
    if lt is None:
        import libtorrent

        lt = libtorrent
    return lt


from .errors import DownloadError

MAGNET_PREFIX = "magnet:?"


class TorrentEngine:
    def __init__(self) -> None:
        self._session: lt.session | None = None
        self._handles: dict[str, Any] = {}

    # ---------------------------------------------------------------- 会话
    def ensure(self, settings: dict[str, Any]) -> lt.session:
        lib = _libtorrent()
        if self._session is not None:
            return self._session
        port = int(settings.get("bt_port") or 6881)
        self._session = lib.session(
            {
                "listen_interfaces": f"0.0.0.0:{port},[::]:{port}",
                "enable_dht": True,
                "enable_lsd": True,
                "enable_upnp": True,
                "enable_natpmp": True,
                "alert_mask": lib.alert.category_t.status_notification,
                "connections_limit": 400,
            }
        )
        self.apply_limits(settings)
        return self._session

    def apply_limits(self, settings: dict[str, Any]) -> None:
        if self._session is None:
            return
        download = int(settings.get("global_speed_limit") or 0) * 1024
        upload = int(settings.get("bt_upload_limit") or 0) * 1024
        self._session.apply_settings(
            {"download_rate_limit": download, "upload_rate_limit": upload}
        )

    # ---------------------------------------------------------------- 增删
    def add_magnet(self, task_id: str, magnet: str, save_path: Path, settings: dict[str, Any]) -> Any:
        session = self.ensure(settings)
        try:
            params = lt.parse_magnet_uri(magnet)
        except Exception as exc:  # 非法 info-hash / 缺 info-hash / 不支持的协议
            raise DownloadError(f"磁力链接无效：{exc}") from exc
        params.save_path = str(save_path)
        handle = session.add_torrent(params)
        self._handles[task_id] = handle
        return handle

    def add_torrent_bytes(self, task_id: str, data: bytes, save_path: Path, settings: dict[str, Any]) -> Any:
        lib = _libtorrent()
        session = self.ensure(settings)
        try:
            info = lib.torrent_info(lib.bdecode(data))
        except Exception as exc:  # 非法种子文件
            raise DownloadError(f"种子文件解析失败：{exc}") from exc
        params = lib.add_torrent_params()
        params.ti = info
        params.save_path = str(save_path)
        handle = session.add_torrent(params)
        self._handles[task_id] = handle
        return handle

    def handle(self, task_id: str) -> Any:
        return self._handles.get(task_id)

    def pause(self, task_id: str) -> None:
        handle = self._handles.get(task_id)
        if handle is not None:
            handle.pause()

    def resume(self, task_id: str) -> None:
        handle = self._handles.get(task_id)
        if handle is not None:
            handle.resume()

    def remove(self, task_id: str, delete_files: bool = False) -> None:
        handle = self._handles.pop(task_id, None)
        if handle is None or self._session is None:
            return
        lib = _libtorrent()
        option = lib.options_t.delete_files if delete_files else 0
        try:
            self._session.remove_torrent(handle, option)
        except RuntimeError:
            pass

    # ---------------------------------------------------------------- 状态
    def status(self, task_id: str) -> dict[str, Any] | None:
        handle = self._handles.get(task_id)
        if handle is None:
            return None
        try:
            state = handle.status()
        except RuntimeError:
            return None
        files = 0
        if state.has_metadata:
            info = handle.torrent_file()
            files = info.num_files() if info else 0
        return {
            "progress": float(state.progress),
            "total": int(state.total_wanted),
            "done": int(state.total_wanted_done),
            "rate": int(state.download_rate),
            "upload_rate": int(state.upload_rate),
            "peers": int(state.num_peers),
            "seeds": int(state.num_seeds),
            "name": state.name or "",
            "has_metadata": bool(state.has_metadata),
            "finished": bool(state.is_seeding) or float(state.progress) >= 0.9999,
            "files": files,
            "state": str(state.state),
        }

    def shutdown(self) -> None:
        self._handles.clear()
        self._session = None
