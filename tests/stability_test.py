"""在临时数据库中复现启动、配置和运行环境故障。"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from app import config, main
from app.api.subscriptions import list_subscriptions
from app.config import DEFAULT_SETTINGS
from app.core.engine import Engine
from app.core.feed import FeedItem
from app.store.db import Database
from app.store.repo import SettingsRepo, SubscriptionRepo, TaskRepo


class StabilityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = Database(self.root / "test.db")
        self.addCleanup(self.db.close)
        self.tasks = TaskRepo(self.db)
        self.subs = SubscriptionRepo(self.db)

    def engine(self):
        engine = Engine(self.tasks, SettingsRepo(self.db), self.subs)
        self.addAsyncCleanup(engine.stop)
        return engine

    def saved(self, key, raw):
        self.db.execute("INSERT INTO settings VALUES (?, ?)", (key, raw))

    def record(self, name):
        return self.tasks.create({
            "url": "https://example.invalid/" + name, "filename": name,
            "directory": str(self.root), "status": "paused",
        })

    async def test_invalid_settings_do_not_hide_valid_values_or_break_startup(self):
        bad = {
            "global_speed_limit": '"broken"', "connections": "400",
            "max_concurrent_tasks": "null", "task_speed_limit": "NaN",
            "download_dir": '"\\u0000bad"', "update_source": "[]", "bt_port": "-1",
            "user_agent": '"\\ud800"', "cookie_file": "{" * 1200,
        }
        for key, raw in bad.items():
            self.saved(key, raw)
        self.saved("ui_theme", '"sunrise"')
        self.saved("auto_start", "false")
        engine = self.engine()
        await engine.start()
        settings = engine.settings()
        for key in bad:
            self.assertEqual(settings[key], DEFAULT_SETTINGS[key], key)
        self.assertEqual(settings["ui_theme"], "sunrise")
        self.assertIs(settings["auto_start"], False)
        json.dumps(engine.snapshot(), ensure_ascii=False, allow_nan=False).encode()
        self.assertEqual(set(engine.diagnostics()["invalid_settings"]), set(bad))
        self.assertEqual(self.db.query_one("SELECT value FROM settings WHERE key='connections'")["value"], "400")
        await engine.update_settings({"connections": DEFAULT_SETTINGS["connections"]})
        self.assertNotIn("connections", engine.diagnostics()["invalid_settings"])
        self.assertEqual(self.db.query_one("SELECT value FROM settings WHERE key='connections'")["value"],
                         json.dumps(DEFAULT_SETTINGS["connections"]))

    async def test_unreadable_task_is_isolated_without_deleting_history(self):
        good, bad = self.record("valid"), self.record("broken")
        self.db.execute("UPDATE tasks SET downloaded = 'bad' WHERE id = ?", (bad["id"],))
        engine = self.engine()
        await engine.start()
        self.assertEqual([t["id"] for t in engine.snapshot()["tasks"]], [good["id"]])
        self.assertEqual(engine.diagnostics()["recent_errors"][-1]["component"], "task-restore")
        self.assertEqual(self.tasks.get(bad["id"])["downloaded"], "bad")

    async def test_malformed_json_columns_do_not_break_task_list(self):
        task = self.record("task")
        self.db.execute("UPDATE tasks SET mirrors='{}', headers='true', meta=? WHERE id=?",
                        ("[" * 1500, task["id"]))
        engine = self.engine()
        await engine.start()
        restored = engine.get(task["id"])
        self.assertEqual(restored.mirrors, [])
        self.assertEqual(restored.headers, {})
        self.assertEqual(restored.extra, {})

    async def test_damaged_ids_and_nonfinite_dates_are_not_loaded(self):
        invalid, other = self.record("invalid"), self.record("other")
        self.db.execute("UPDATE tasks SET id='..' WHERE id=?", (invalid["id"],))
        self.db.execute("UPDATE tasks SET created_at=? WHERE id=?", (float("inf"), other["id"]))
        engine = self.engine()
        await engine.start()
        self.assertEqual(engine.snapshot()["tasks"], [])
        self.assertEqual(len(self.tasks.list()), 2)

    async def test_bad_saved_proxy_blocks_requests_until_settings_are_repaired(self):
        self.saved("proxy", json.dumps("http://name:secret@proxy.invalid:bad"))
        task = self.record("paused")
        engine = self.engine()
        await engine.start()
        self.assertFalse(engine.diagnostics()["http_client_ready"])
        self.assertNotIn("secret", json.dumps(engine.diagnostics()))
        with self.assertRaises(httpx.ProxyError) as error:
            await engine.client.get("https://example.invalid/foo")
        self.assertNotIn("secret", str(error.exception))
        blocked = engine.client
        await engine.update_settings({"connections": 7})
        self.assertIs(engine.client, blocked)
        await engine.update_settings({"proxy": ""})
        self.assertTrue(engine.diagnostics()["http_client_ready"])
        self.assertIsNot(engine.client, blocked)
        self.assertIs(engine.get(task["id"])._client, engine.client)
        self.assertEqual(SettingsRepo(self.db).get("proxy"), "")

    async def test_corrupt_proxy_value_needs_explicit_repair(self):
        self.saved("proxy", "[]")
        engine = self.engine()
        await engine.start()
        with self.assertRaises(httpx.ProxyError):
            await engine.client.get("https://example.invalid/foo")
        await engine.update_settings({"proxy": ""})
        self.assertTrue(engine.diagnostics()["http_client_ready"])
        self.assertNotIn("proxy", SettingsRepo(self.db).invalid_keys)

    async def test_supported_socks_proxies_can_be_saved_and_loaded(self):
        engine = self.engine()
        await engine.start()
        for scheme in ("socks5", "socks5h"):
            proxy = f"{scheme}://127.0.0.1:1080"
            await engine.update_settings({"proxy": proxy})
            self.assertEqual(SettingsRepo(self.db).get("proxy"), proxy)
            self.assertTrue(engine.diagnostics()["http_client_ready"])
        await engine.stop()
        restored = self.engine()
        await restored.start()
        self.assertTrue(restored.diagnostics()["http_client_ready"])
        self.assertEqual(restored.settings()["proxy"], proxy)

    async def test_missing_socks_component_preserves_settings_for_repair(self):
        proxy = "socks5://127.0.0.1:1080"
        self.saved("proxy", json.dumps(proxy))
        engine = self.engine()
        with patch.dict(sys.modules, socksio=None):
            await engine.start()
            self.assertFalse(engine.diagnostics()["http_client_ready"])
            self.assertEqual(engine.settings()["proxy"], proxy)
        self.assertTrue(await engine.reload_client_if_needed())
        self.assertTrue(engine.diagnostics()["http_client_ready"])

    async def test_missing_ca_bundle_can_be_repaired_without_restart(self):
        engine = self.engine()
        with patch.dict(os.environ, SSL_CERT_FILE=str(self.root / "missing.pem")):
            await engine.start()
            self.assertFalse(engine.diagnostics()["http_client_ready"])
            with self.assertRaises(httpx.ProxyError):
                await engine.client.get("https://example.invalid/foo")
            with self.assertRaises(ValueError):
                await engine.update_settings({"proxy": "http://example.invalid:8080"})
            self.assertEqual(engine.settings()["proxy"], "")
        self.assertTrue(await engine.reload_client_if_needed())
        self.assertTrue(engine.diagnostics()["http_client_ready"])

    async def test_malformed_system_proxy_does_not_disable_the_scheduler(self):
        engine = self.engine()
        bad = "http://proxy.invalid:bad"
        with patch.dict(os.environ, HTTP_PROXY=bad, HTTPS_PROXY=bad, NO_PROXY=""):
            await engine.start()
            self.assertFalse(engine.diagnostics()["http_client_ready"])
            self.assertTrue(all(engine.diagnostics()["background_loops"].values()))
            self.assertEqual(engine.settings()["proxy"], "")
        self.assertTrue(await engine.reload_client_if_needed())
        self.assertTrue(engine.diagnostics()["http_client_ready"])

    def test_new_install_skips_unwritable_drive_and_keeps_existing_db(self):
        first, second = self.root / "盘一", self.root / "盘二"
        for drive in (first, second):
            drive.mkdir()
        (first / "Ferry数据").write_text("occupied")
        (first / "Ferry下载").write_text("occupied")
        with patch.object(config, "_drive_roots", return_value=[first, second], create=True), \
                patch.object(config, "FROZEN", True), patch.dict(
                    os.environ, FERRY_DATA_DIR="", DUOCHENG_DATA_DIR="", LOCALAPPDATA=str(self.root)
                ):
            self.assertEqual(config._data_root(), second / "Ferry数据")
            self.assertEqual(config.writable_download_dir(), second / "Ferry下载")
            self.assertEqual(list((second / "Ferry下载").iterdir()), [])
            old = self.root / "Ferry数据" / "duocheng.db"
            old.parent.mkdir()
            old.write_bytes(b"preserve")
            self.assertEqual(config._data_root(), old.parent)
            self.assertEqual(old.read_bytes(), b"preserve")
            with patch.dict(os.environ, FERRY_DATA_DIR=str(first / "Ferry数据")):
                self.assertEqual(config._data_root(), first / "Ferry数据")

    async def test_unavailable_download_drive_does_not_block_local_api(self):
        occupied = self.root / "不可用 目录"
        occupied.write_text("untouched")
        self.saved("download_dir", json.dumps(str(occupied)))
        app = main.create_app()
        with patch.object(config, "DATA_DIR", self.root), \
                patch.object(config, "TASK_WORKSPACE", self.root / "tasks"), \
                patch.dict(config.DEFAULT_SETTINGS, download_dir=str(occupied)), \
                patch.object(main, "Database", return_value=self.db), \
                patch("app.api.system.detect_local_proxy", return_value={}):
            async with main.lifespan(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost",
                headers={"x-duocheng-client": "1"},
            ) as client:
                self.assertEqual((await client.get("/api/system/ping")).status_code, 200)
                overview = (await client.get("/api/system/overview")).json()
                self.assertEqual(overview["download_dir"], str(occupied))
                self.assertIsNone(overview["disk"])
                result = await client.post("/api/tasks", json={"url": "https://example.invalid/test"})
                self.assertEqual(result.status_code, 400)
                good = self.root / "新的目录"
                saved = await client.patch("/api/settings", json={"download_dir": str(good)})
                self.assertEqual(saved.status_code, 200)
                self.assertGreater((await client.get("/api/system/overview")).json()["disk"]["total"], 0)
                self.assertEqual(occupied.read_text(), "untouched")

    async def test_startup_failure_closes_db_and_both_clients(self):
        app = main.create_app()
        self.saved("download_dir", json.dumps(str(self.root)))
        engine = self.engine()
        with patch.object(main, "ensure_dirs"), patch.object(main, "Database", return_value=self.db), \
                patch.object(main, "Engine", return_value=engine), \
                patch.object(engine.repo, "reset_stale", side_effect=sqlite3.OperationalError("locked")):
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                async with main.lifespan(app):
                    self.fail("不能在恢复失败时进入服务状态")
        self.assertTrue(engine.client.is_closed)
        self.assertTrue(engine._direct_client.is_closed)
        with self.assertRaises(sqlite3.ProgrammingError):
            self.db.health()

    async def test_bad_subscription_rebuilds_baseline_without_replaying_history(self):
        for name in ("good", "bad"):
            sub = self.subs.create({"url": f"https://{name}.invalid/feed", "directory": str(self.root)})
        self.db.execute("UPDATE subscriptions SET interval_min='bad', last_check=1, seen='[{}]' WHERE id=?",
                        (sub["id"],))
        engine = self.engine()
        await engine.start()
        items = [FeedItem("old", "old", link="https://example.invalid/old")]
        with patch("app.core.engine.fetch_feed", return_value=items), \
                patch("app.core.engine.build_record") as build:
            await engine.poll_subscriptions()
            build.assert_not_called()
        rows = await list_subscriptions(SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(engine=engine))))
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(row["seen"], 1)
            self.assertGreater(row["next_check"], 0)


if __name__ == "__main__":
    unittest.main()
