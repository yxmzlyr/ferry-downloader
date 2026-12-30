"""在临时数据库中验证订阅基线、重试和并发检查。"""
from __future__ import annotations

import asyncio
import os
import socket
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from app.core.engine import Engine, MAX_SEEN_ITEMS
from app.core.errors import DownloadError
from app.core.feed import FeedItem, fetch_feed
from app.core import updater
from app.store.db import Database
from app.store.repo import SettingsRepo, SubscriptionRepo, TaskRepo


class RedirectTests(unittest.IsolatedAsyncioTestCase):
    async def _check_redirect(self, fetch):
        requests, lookups = [], []

        async def resolve(host, port, **kwargs):
            lookups.append(host)
            address = "8.8.8.8" if host == "source.invalid" else "192.168.1.1"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

        def redirect(request):
            requests.append(request.url.host)
            return httpx.Response(302, headers={"Location": "https://private.invalid/file"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(redirect)) as client:
            with patch.dict(os.environ, FERRY_TEST_ALLOW_LOCAL_URLS="0"), \
                    patch.object(asyncio.get_running_loop(), "getaddrinfo", side_effect=resolve):
                with self.assertRaisesRegex(DownloadError, "内网"):
                    await fetch(client, "https://source.invalid/file")
        self.assertEqual(requests, ["source.invalid"])
        self.assertEqual(lookups, ["source.invalid", "private.invalid"])

    async def test_rss_checks_redirect_before_connecting(self):
        await self._check_redirect(fetch_feed)

    async def test_update_checks_redirect_before_connecting(self):
        await self._check_redirect(updater._get_with_retry)


class SubscriptionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Database(Path(tmp.name) / "subscriptions.db")
        self.db = db
        self.addCleanup(db.close)
        self.subs = SubscriptionRepo(db)
        self.engine = Engine(TaskRepo(db), SettingsRepo(db), self.subs)
        self.engine.settings_repo.patch({"auto_start": False})
        self.engine._client = httpx.AsyncClient(transport=httpx.MockTransport(self.unexpected))
        self.addAsyncCleanup(self.engine.stop)
        self.sub = self.subs.create({"url": "https://feed.invalid/rss", "directory": tmp.name})
        self.items = []
        self.fetch = self.enterContext(patch("app.core.engine.fetch_feed", return_value=self.items))
        self.enterContext(patch("app.core.engine.validate_public_http_url", side_effect=lambda url: url))
        self.probe = self.enterContext(patch("app.core.creator.probe_link", side_effect=self.profile))

    @staticmethod
    def unexpected(request):
        raise AssertionError("不应访问真实网络")

    @staticmethod
    async def profile(client, url, *args, **kwargs):
        return {"filename": url.rsplit("/", 1)[-1], "total": 8, "ranges": True}

    def feed(self, *ids):
        self.items[:] = [FeedItem(str(i), str(i), link=f"https://files.invalid/{i}.bin") for i in ids]

    def current(self):
        return self.subs.get(self.sub["id"])

    async def check(self):
        return await self.engine.check_subscription(self.current())

    async def test_backlog_rolls_over_without_duplicates(self):
        self.feed(0)
        self.assertEqual(await self.check(), 0)
        self.feed(7, 6, 5, 4, 3, 2, 1, 1, 0)
        self.assertEqual(await self.check(), 5)
        self.assertEqual(await self.check(), 2)
        self.assertEqual(await self.check(), 0)
        self.assertEqual(sorted(row["filename"] for row in self.engine.repo.list()),
                         [f"{i}.bin" for i in range(1, 8)])

    async def test_transient_failure_retries_once_next_round(self):
        await self.check()
        self.feed(1, 1)
        self.probe.side_effect = DownloadError("simulated disconnect")
        self.assertEqual(await self.check(), 0)
        self.assertEqual(self.probe.await_count, 1)
        self.probe.side_effect = self.profile
        self.assertEqual(await self.check(), 1)
        self.assertEqual(await self.check(), 0)
        self.assertEqual(len(self.engine.repo.list()), 1)

    async def test_manual_and_automatic_checks_share_one_fetch(self):
        self.subs.update(self.sub["id"], last_check=1)
        self.feed(1)
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed(*args):
            entered.set()
            await release.wait()
            return self.items

        self.fetch.side_effect = delayed
        poll = asyncio.create_task(self.engine.poll_subscriptions())
        await asyncio.wait_for(entered.wait(), 2)
        manual = asyncio.create_task(self.check())
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(poll, manual)
        self.assertEqual(self.fetch.await_count, 1)
        self.assertEqual(len(self.engine.repo.list()), 1)

    async def test_delete_during_probe_leaves_no_orphan(self):
        await self.check()
        self.feed(1)

        async def remove(*args, **kwargs):
            self.subs.delete(self.sub["id"])
            return await self.profile(*args, **kwargs)

        self.probe.side_effect = remove
        self.assertEqual(await self.check(), 0)
        self.assertEqual(self.engine.repo.list(), [])

    async def test_new_url_resets_baseline(self):
        self.feed(1)
        await self.check()
        self.subs.update(self.sub["id"], url="https://feed.invalid/new")
        self.feed("old-a", "old-b")
        self.assertEqual(await self.check(), 0)
        self.assertEqual(set(self.current()["seen"]), {"old-a", "old-b"})
        self.assertEqual(self.engine.repo.list(), [])

    async def test_history_older_than_window_is_not_downloaded(self):
        self.feed(*range(MAX_SEEN_ITEMS + 4))
        self.assertEqual(await self.check(), 0)
        self.assertEqual(await self.check(), 0)
        self.assertEqual(len(self.current()["seen"]), MAX_SEEN_ITEMS)

    async def test_seen_write_failure_rolls_back_task_and_allows_retry(self):
        await self.check()
        self.feed(1)
        self.db.execute(
            "CREATE TRIGGER fail_seen BEFORE UPDATE OF seen ON subscriptions "
            "BEGIN SELECT RAISE(ROLLBACK, 'simulated write failure'); END"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            await self.check()
        self.assertEqual(self.engine.repo.list(), [])
        self.assertEqual(self.engine.snapshot()["tasks"], [])
        self.db.execute("DROP TRIGGER fail_seen")
        self.assertEqual(await self.check(), 1)
        self.assertEqual(len(self.engine.repo.list()), 1)


if __name__ == "__main__":
    unittest.main()
