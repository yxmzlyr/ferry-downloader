"""SQLite 持久层：任务表 + 设置表。轻量应用，直接用标准库 sqlite3。"""
from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

from ..config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id            TEXT PRIMARY KEY,
    url           TEXT NOT NULL,
    mirrors       TEXT NOT NULL DEFAULT '[]',
    filename      TEXT NOT NULL,
    directory     TEXT NOT NULL,
    total         INTEGER NOT NULL DEFAULT 0,
    downloaded    INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'queued',
    connections   INTEGER NOT NULL DEFAULT 8,
    headers       TEXT NOT NULL DEFAULT '{}',
    checksum_type TEXT,
    checksum      TEXT,
    etag          TEXT,
    last_modified TEXT,
    content_type  TEXT,
    ranges        INTEGER NOT NULL DEFAULT 1,
    kind          TEXT NOT NULL DEFAULT 'http',
    meta          TEXT NOT NULL DEFAULT '{}',
    error         TEXT,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    finished_at   REAL
);
CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at DESC);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS subscriptions (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    url          TEXT NOT NULL,
    directory    TEXT NOT NULL,
    keywords     TEXT NOT NULL DEFAULT '',
    interval_min INTEGER NOT NULL DEFAULT 30,
    enabled      INTEGER NOT NULL DEFAULT 1,
    last_check   REAL,
    seen         TEXT NOT NULL DEFAULT '[]',
    created_at   REAL NOT NULL
);
"""


class Database:
    """单连接 + 互斥锁。写操作本身很快，够用且不容易踩并发坑。"""

    def __init__(self, path: Path = DB_PATH) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=5.0)
        self._closed = False
        try:
            self._initialize()
        except BaseException:
            self._conn.close()
            raise

    def _initialize(self) -> None:
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        # 旧库缺列会在这里补上（CREATE TABLE IF NOT EXISTS 对已存在的旧表不生效，
        # 只能靠 ALTER TABLE ADD COLUMN 迁移，否则 SELECT/INSERT 直接崩）。
        self._ensure_columns("tasks", {
            "ranges": "INTEGER NOT NULL DEFAULT 1",
            "kind": "TEXT NOT NULL DEFAULT 'http'",
            "meta": "TEXT NOT NULL DEFAULT '{}'",
        })
        self._ensure_columns("subscriptions", {
            "seen": "TEXT NOT NULL DEFAULT '[]'",
        })

    def _ensure_columns(self, table: str, columns: dict[str, str]) -> None:
        """为指定表补齐缺失列（幂等）。columns: {列名: 列定义}。"""
        try:
            existing = {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})")}
        except sqlite3.OperationalError:
            # 表不存在时，SCHEMA 里的 CREATE TABLE 已经建好，这里无需处理。
            return
        for name, decl in columns.items():
            if name not in existing:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
            return [dict(row) for row in rows]

    def query_one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """同步操作共用一次提交，任一步失败时由 SQLite 回滚整组写入。"""
        with self._lock:
            if self._conn.in_transaction:
                yield
                return
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                yield

    def execute(self, sql: str, params: Iterable[Any] = ()) -> None:
        with self.transaction():
            self._conn.execute(sql, tuple(params))

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            try:
                self._conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            finally:
                self._conn.close()
                self._closed = True

    def health(self) -> bool:
        with self._lock:
            return self._conn.execute("SELECT 1").fetchone()[0] == 1
