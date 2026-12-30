"""使用临时 SQLite 和可控任务验证调度、暂停和文件归属。"""
from __future__ import annotations

import asyncio
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from fastapi import HTTPException

from app.api.settings import patch_settings
from app.api.tasks import create_task
from app.core.base_task import BaseTask
from app.core.engine import Engine
from app.models import SettingsPatch, TaskCreate
from app.store.db import Database
from app.store.repo import SettingsRepo, SubscriptionRepo, TaskRepo


class EngineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        db = Database(self.root / "queue.db")
        self.db = db
        self.addCleanup(db.close)
        self.settings = SettingsRepo(db)
        self.settings.patch({"max_concurrent_tasks": 1, "auto_start": True, "update_source": ""})
        self.engine = Engine(TaskRepo(db), self.settings, SubscriptionRepo(db))
        self.starts = starts = asyncio.Queue()

        class ControlledTask(BaseTask):
            async def _run(self):
                self.status = "downloading"
                starts.put_nowait(self.filename)
                await self.stop.wait()
                self.status = "paused"

        self.engine.register_task_builder("controlled", lambda row, kwargs: ControlledTask(row, **kwargs))
        await self.engine.start()
        self.addAsyncCleanup(self.engine.stop)

    def create(self, name, status="queued", kind="controlled"):
        row = self.engine.repo.create({
            "url": "https://example.invalid/" + name, "filename": name,
            "directory": str(self.root), "status": status, "kind": kind,
        })
        task = self.engine.create(row, autostart=status == "queued")
        task.workspace = self.root / task.id
        return task

    async def next_start(self):
        return await asyncio.wait_for(self.starts.get(), timeout=2)

    async def test_paused_task_rejoins_at_end_once(self):
        a = self.create("a")
        b = self.create("b")
        self.create("c")
        self.assertEqual(await self.next_start(), "a")
        await self.engine.pause(b.id)
        await self.engine.resume(b.id)
        await self.engine.resume(b.id)
        await self.engine.pause(a.id)
        self.assertEqual(await self.next_start(), "c")
        self.assertEqual(self.engine.diagnostics()["queue_size"], 1)
        self.assertEqual(self.engine.diagnostics()["queued_ids"], 1)
        self.settings.patch({"max_concurrent_tasks": 2})
        self.engine.apply_settings()
        self.assertEqual(await self.next_start(), "b")
        self.assertEqual(self.engine.diagnostics()["running_slots"], 2)
        self.assertEqual(self.engine.diagnostics()["queue_size"], 0)

    async def test_resume_completed_item_does_not_restart_it(self):
        task = self.create("done", status="done")
        await self.engine.resume(task.id)
        self.assertEqual(task.status, "done")
        self.assertEqual(self.engine.diagnostics()["queue_size"], 0)

    async def test_direct_api_persists_one_paused_task(self):
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(engine=self.engine)))
        payload = TaskCreate(url="https://files.invalid/item.bin", directory=str(self.root), start=False)
        profile = {"filename": "item.bin", "total": 8, "ranges": True}
        with patch("app.core.creator.probe_link", return_value=profile):
            result = await create_task(request, payload)
        self.assertEqual(result["status"], "paused")
        self.assertEqual([row["id"] for row in self.engine.repo.list()], [result["id"]])
        self.assertEqual(self.engine.diagnostics()["queue_size"], 0)

    async def test_pause_before_first_run_prevents_work(self):
        task = self.create("pending")
        await asyncio.sleep(0)
        await self.engine.pause(task.id)
        for _ in range(3):
            await asyncio.sleep(0)
        self.assertTrue(self.starts.empty())
        self.assertEqual(task.status, "paused")

    async def test_torrent_handle_resumes_only_with_a_free_slot(self):
        blocker = self.create("a")
        await self.next_start()
        task = self.create("bt", status="paused", kind="torrent")
        resumed = asyncio.Event()
        state = dict(has_metadata=False, peers=0, seeds=0, upload_rate=0, total=0, done=0, finished=False)
        with patch.object(self.engine._torrent, "status", return_value=state), \
                patch.object(self.engine._torrent, "resume", side_effect=lambda _: resumed.set()):
            await self.engine.resume(task.id)
            self.assertFalse(resumed.is_set())
            await self.engine.pause(blocker.id)
            await asyncio.wait_for(resumed.wait(), 2)
            await self.engine.pause(task.id)

    async def test_delete_unfinished_task_preserves_same_named_file(self):
        path = self.root / "existing.bin"
        path.write_bytes(b"original")
        task = self.create(path.name, status="paused", kind="http")
        self.engine.remove(task.id, delete_files=True)
        self.assertTrue(path.exists())
        self.assertEqual(path.read_bytes(), b"original")
        finished = self.create(path.name, status="done", kind="http")
        self.engine.remove(finished.id, delete_files=True)
        self.assertFalse(path.exists())

    async def test_failed_checkpoint_retries_and_keeps_other_progress(self):
        first, second = self.create("a"), self.create("b")
        self.settings.patch({"max_concurrent_tasks": 2})
        self.engine.apply_settings()
        await self.next_start()
        await self.next_start()
        first._downloaded, second._downloaded = 10, 20
        update = self.engine.repo.update

        def fail_one(task_id, **changes):
            if task_id == first.id:
                raise OSError("simulated busy store")
            update(task_id, **changes)

        with patch.object(self.engine.repo, "update", side_effect=fail_one):
            self.engine._persist_progress()
        self.assertEqual(self.engine.repo.get(second.id)["downloaded"], 20)
        self.assertEqual(self.engine.diagnostics()["recent_errors"][-1]["component"], "progress-save")
        self.engine._persist_progress()
        self.assertEqual(self.engine.repo.get(first.id)["downloaded"], 10)

    async def test_bad_proxy_keeps_previous_settings_and_pool(self):
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(engine=self.engine)))
        previous, client = self.settings.all(), self.engine.client
        changes = SettingsPatch(proxy="http://proxy.invalid:8080", global_speed_limit=123)
        with patch.object(self.engine, "_new_client", side_effect=ValueError("invalid proxy")):
            with self.assertRaises(HTTPException) as raised:
                await patch_settings(request, changes)
        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(self.settings.all(), previous)
        self.assertEqual(SettingsRepo(self.db).all(), previous)
        self.assertIs(self.engine.client, client)

    async def test_settings_second_write_failure_rolls_back_db_and_cache(self):
        previous = self.settings.all()
        self.db.execute(
            "CREATE TRIGGER reject_connections BEFORE INSERT ON settings WHEN NEW.key = 'connections' "
            "BEGIN SELECT RAISE(ROLLBACK, 'simulated write failure'); END"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.settings.patch({"global_speed_limit": 123, "connections": 17})
        self.assertEqual(SettingsRepo(self.db).all(), previous)
        self.assertEqual(self.settings.all(), previous)


if __name__ == "__main__":
    unittest.main()
