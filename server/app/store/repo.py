"""任务与设置的仓储层，隔离 SQL 细节。"""
from __future__ import annotations

import json
import math
import time
import uuid
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from ..config import DEFAULT_SETTINGS, LEGACY_DOWNLOAD_DIR, LEGACY_UPDATE_HOSTS, writable_download_dir
from ..models import SettingsPatch, SubscriptionCreate, SubscriptionPatch
from .db import Database

TASK_FIELDS = (
    "id", "url", "mirrors", "filename", "directory", "total", "downloaded", "status",
    "connections", "headers", "checksum_type", "checksum", "etag", "last_modified",
    "content_type", "ranges", "kind", "meta", "error", "created_at", "updated_at", "finished_at",
)
_STRINGS = TypeAdapter(list[str])
_FIELD_ADAPTERS = {
    "mirrors": _STRINGS,
    "headers": TypeAdapter(dict[str, str]),
    "meta": TypeAdapter(dict[str, Any]),
}


def _decode(row: dict[str, Any]) -> dict[str, Any]:
    for field, adapter in _FIELD_ADAPTERS.items():
        try:
            row[field] = adapter.validate_json(row.get(field), strict=True)
        except (TypeError, ValueError):
            row[field] = [] if field == "mirrors" else {}
    return row


class TaskRepo:
    def __init__(self, db: Database) -> None:
        self._db = db

    def list(self) -> list[dict[str, Any]]:
        rows = self._db.query("SELECT * FROM tasks ORDER BY created_at DESC")
        return [_decode(row) for row in rows]

    def get(self, task_id: str) -> dict[str, Any] | None:
        row = self._db.query_one("SELECT * FROM tasks WHERE id = ?", (task_id,))
        return _decode(row) if row else None

    def create(self, data: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        record = {
            "id": uuid.uuid4().hex[:12],
            "mirrors": json.dumps(data.get("mirrors") or [], ensure_ascii=False),
            "headers": json.dumps(data.get("headers") or {}, ensure_ascii=False),
            "total": int(data.get("total") or 0),
            "downloaded": 0,
            "status": data.get("status", "queued"),
            "connections": int(data.get("connections") or 8),
            "checksum_type": data.get("checksum_type"),
            "checksum": data.get("checksum"),
            "etag": data.get("etag"),
            "last_modified": data.get("last_modified"),
            "content_type": data.get("content_type"),
            "ranges": 1 if data.get("ranges", True) else 0,
            "kind": data.get("kind", "http"),
            "meta": json.dumps(data.get("meta") or {}, ensure_ascii=False),
            "error": None,
            "created_at": now,
            "updated_at": now,
            "finished_at": None,
            "url": data["url"],
            "filename": data["filename"],
            "directory": data["directory"],
        }
        columns = ", ".join(record.keys())
        marks = ", ".join("?" for _ in record)
        self._db.execute(f"INSERT INTO tasks ({columns}) VALUES ({marks})", record.values())
        return self.get(record["id"])  # type: ignore[return-value]

    def update(self, task_id: str, **fields: Any) -> None:
        allowed = {
            "status", "downloaded", "total", "error", "filename", "connections",
            "finished_at", "etag", "last_modified", "content_type", "directory", "ranges",
            "kind", "meta",
        }
        patch = {}
        for key, value in fields.items():
            if key not in allowed:
                continue
            patch[key] = json.dumps(value, ensure_ascii=False) if key in _FIELD_ADAPTERS else value
        if not patch:
            return
        patch["updated_at"] = time.time()
        assignments = ", ".join(f"{key} = ?" for key in patch)
        self._db.execute(
            f"UPDATE tasks SET {assignments} WHERE id = ?", (*patch.values(), task_id)
        )

    def delete(self, task_id: str) -> None:
        self._db.execute("DELETE FROM tasks WHERE id = ?", (task_id,))

    def reset_stale(self) -> None:
        """应用重启后，上次处于运行态的任务统一回到暂停态，等待用户继续。"""
        self._db.execute(
            "UPDATE tasks SET status = 'paused' WHERE status IN "
            "('downloading', 'merging', 'probing', 'queued')"
        )


class SubscriptionRepo:
    """RSS 订阅。`seen` 里保存最近推送过的条目 id，用来去重。"""

    FIELDS = ("name", "url", "directory", "keywords", "interval_min", "enabled", "last_check", "seen")

    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _decode(row: dict[str, Any]) -> dict[str, Any]:
        try:
            row["seen"] = _STRINGS.validate_json(row.get("seen"), strict=True)
        except (TypeError, ValueError):
            # 已见记录损坏时只重建基线，不能把历史条目当作新任务。
            row["seen"] = []
            row["last_check"] = None
        last = row.get("last_check")
        if not isinstance(last, (int, float)) or not math.isfinite(last) or last < 0:
            row["last_check"] = None
        try:
            interval = SubscriptionPatch(interval_min=row.get("interval_min")).interval_min
        except ValueError:
            interval = None
        row["interval_min"] = interval or SubscriptionCreate.model_fields["interval_min"].default
        row["enabled"] = row.get("enabled") == 1
        return row

    def list(self) -> list[dict[str, Any]]:
        rows = self._db.query("SELECT * FROM subscriptions ORDER BY created_at DESC")
        return [self._decode(row) for row in rows]

    def get(self, sub_id: str) -> dict[str, Any] | None:
        row = self._db.query_one("SELECT * FROM subscriptions WHERE id = ?", (sub_id,))
        return self._decode(row) if row else None

    def create(self, data: dict[str, Any]) -> dict[str, Any]:
        row = {
            "id": uuid.uuid4().hex[:10],
            "name": data.get("name") or "未命名订阅",
            "url": data["url"],
            "directory": data["directory"],
            "keywords": data.get("keywords") or "",
            "interval_min": int(data.get("interval_min") or 30),
            "enabled": 1 if data.get("enabled", True) else 0,
            "last_check": None,
            "seen": "[]",
            "created_at": time.time(),
        }
        columns = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        self._db.execute(f"INSERT INTO subscriptions ({columns}) VALUES ({marks})", row.values())
        return self.get(row["id"])  # type: ignore[return-value]

    def update(self, sub_id: str, **fields: Any) -> dict[str, Any] | None:
        patch: dict[str, Any] = {}
        for key, value in fields.items():
            if key not in self.FIELDS or value is None:
                continue
            if key in ("enabled",):
                value = 1 if value else 0
            if key == "seen":
                value = json.dumps(value, ensure_ascii=False)
            patch[key] = value
        if "url" in patch:
            current = self.get(sub_id)
            if current and current["url"] != patch["url"]:
                # 更换源后，首次检查只记录新源的基线。
                patch.update(seen="[]", last_check=None)
        if patch:
            assignments = ", ".join(f"{key} = ?" for key in patch)
            self._db.execute(
                f"UPDATE subscriptions SET {assignments} WHERE id = ?", (*patch.values(), sub_id)
            )
        return self.get(sub_id)

    def delete(self, sub_id: str) -> None:
        self._db.execute("DELETE FROM subscriptions WHERE id = ?", (sub_id,))

    def add_item(
        self, sub: dict[str, Any], data: dict[str, Any], seen: list[str]
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """旧订阅快照不能产生任务，任务与已处理标记必须同时落库。"""
        with self._db.transaction():
            if self.get(sub["id"]) != sub:
                return None
            record = TaskRepo(self._db).create(data)
            updated = self.update(sub["id"], seen=seen)
            if updated is None:
                raise RuntimeError("订阅记录已失效")
            return record, updated


class SettingsRepo:
    def __init__(self, db: Database) -> None:
        self._db = db
        self.invalid_keys: set[str] = set()
        self._cache: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        values = dict(DEFAULT_SETTINGS)
        for row in self._db.query("SELECT key, value FROM settings"):
            key = row["key"]
            if key not in values:
                continue
            try:
                raw = json.loads(row["value"])
                if raw is None:
                    raise ValueError("设置值为空")
                checked = SettingsPatch.model_validate({key: raw}, strict=True)
                values[key] = getattr(checked, key)
            except (TypeError, ValueError, RecursionError):
                # 保留原始数据库值，用户主动保存该字段时再修复。
                self.invalid_keys.add(key)
                continue
        # 旧版默认 WorkBuddy 更新源自动平滑迁移到新的 GitHub 更新源
        src = str(values.get("update_source") or "")
        if any(host in src for host in LEGACY_UPDATE_HOSTS):
            new_src = str(DEFAULT_SETTINGS["update_source"])
            values["update_source"] = new_src
            self._db.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                ("update_source", json.dumps(new_src, ensure_ascii=False)),
            )
        return values

    def all(self) -> dict[str, Any]:
        return dict(self._cache)

    def prepare_download_dir(self) -> None:
        """仅为新安装和旧版默认目录选址，离线的自选路径留给用户修正。"""
        legacy = Path(self._cache["download_dir"]) == LEGACY_DOWNLOAD_DIR
        if not legacy and self._db.query_one("SELECT 1 FROM settings WHERE key='download_dir'"):
            return
        directory = writable_download_dir()
        if directory is not None:
            if legacy:
                self.patch({"download_dir": str(directory)})
            else:
                self._cache["download_dir"] = str(directory)

    def get(self, key: str) -> Any:
        return self._cache.get(key, DEFAULT_SETTINGS.get(key))

    def patch(self, changes: dict[str, Any]) -> dict[str, Any]:
        pending: dict[str, Any] = {}
        for key, value in changes.items():
            if value is None or key not in DEFAULT_SETTINGS:
                continue
            if key in ("global_speed_limit", "task_speed_limit", "max_concurrent_tasks", "connections"):
                value = max(0, int(value))
            if key == "max_concurrent_tasks":
                value = max(1, value)
            if key == "connections":
                value = min(32, max(1, value))
            if self._cache.get(key) != value or key in self.invalid_keys:
                pending[key] = value
        if pending:
            with self._db.transaction():
                for key, value in pending.items():
                    self._db.execute(
                        "INSERT INTO settings (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, json.dumps(value, ensure_ascii=False)),
                    )
            self._cache.update(pending)
            self.invalid_keys.difference_update(pending)
        return self.all()
