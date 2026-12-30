"""Ferry 核心单元测试（标准库 unittest，不依赖网络）。"""
from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("FERRY_DATA_DIR", str(ROOT / "tests" / "_unit_data"))
os.environ.setdefault("FERRY_TEST_MODE", "1")

import sys

sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT))
from cache_env import configure as configure_cache  # noqa: E402

configure_cache()

from app.core.creator import detect_kind, magnet_display_name  # noqa: E402
from app.core.feed import match_keywords, parse_feed
from app.core.hls import decrypt, parse_playlist, pick_variant
from app.core.probe import (
    ProbeInfo,
    ProbeSet,
    filename_from_disposition,
    filename_from_url,
    sanitize_filename,
)
from app.core.segment import plan_segments, single_stream
from app.core import updater
from app.core.torrent_task import TorrentTask


class SegmentTests(unittest.TestCase):
    def test_plan_cover_without_gaps(self):
        total = 10 * 1024 * 1024 + 123
        for connections in (1, 2, 8, 32, 100):
            segments = plan_segments(total, connections)
            self.assertEqual(segments[0].start, 0)
            self.assertEqual(segments[-1].end, total - 1)
            for index, segment in enumerate(segments):
                self.assertEqual(segment.index, index)
                self.assertGreater(segment.expected, 0)
                if index:
                    self.assertEqual(segment.start, segments[index - 1].end + 1)
            self.assertEqual(sum(s.expected for s in segments), total)

    def test_small_file_single_range(self):
        segments = plan_segments(1000, 8)
        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0].expected, 1000)

    def test_unknown_size_single_stream(self):
        self.assertIsNone(single_stream()[0].expected)


class FilenameTests(unittest.TestCase):
    def test_sanitize(self):
        self.assertEqual(sanitize_filename("a/b\\c:d*e?.txt"), "a_b_c_d_e_.txt")
        self.assertEqual(sanitize_filename("../../etc/passwd"), "_.._etc_passwd")
        self.assertEqual(sanitize_filename("  . "), "download")
        self.assertEqual(sanitize_filename("CON"), "_CON")
        self.assertEqual(sanitize_filename("nul.txt"), "_nul.txt")
        self.assertNotIn("/", sanitize_filename("..\\..\\x"))
        self.assertLessEqual(len(sanitize_filename("a" * 300 + ".tmp")), 120)

    def test_disposition(self):
        self.assertEqual(
            filename_from_disposition('attachment; filename="report.pdf"'), "report.pdf"
        )
        self.assertEqual(
            filename_from_disposition(
                "attachment; filename=\"fallback.bin\"; "
                "filename*=UTF-8''%E6%8A%A5%E5%91%8A%202026.bin"
            ),
            "报告 2026.bin",
        )
        self.assertIsNone(filename_from_disposition(None))

    def test_url_name(self):
        self.assertEqual(filename_from_url("https://x/y/a%20b.zip?x=1"), "a b.zip")
        self.assertEqual(filename_from_url("https://x/"), "download")


class ProbeSetTests(unittest.TestCase):
    def test_usable_mirrors_require_same_size(self):
        primary = ProbeInfo("http://a/f", 1000, True, "f")
        same = ProbeInfo("http://b/f", 1000, True, "f")
        smaller = ProbeInfo("http://c/f", 900, True, "f")
        norange = ProbeInfo("http://d/f", 1000, False, "f")
        result = ProbeSet(primary, [same, smaller, norange])
        self.assertEqual(result.urls(), ["http://a/f", "http://b/f"])


class HlsTests(unittest.TestCase):
    PLAYLIST = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-MEDIA-SEQUENCE:7
#EXT-X-KEY:METHOD=AES-128,URI="key.bin"
#EXTINF:4.0,
seg0.ts
#EXTINF:4.0,
seg1.ts
#EXT-X-ENDLIST
"""

    def test_parse(self):
        playlist = parse_playlist(self.PLAYLIST, "http://x/v/p.m3u8")
        self.assertEqual(len(playlist.segments), 2)
        self.assertEqual(playlist.segments[0].uri, "http://x/v/seg0.ts")
        self.assertEqual(playlist.segments[0].sequence, 7)
        self.assertEqual(playlist.segments[1].sequence, 8)
        self.assertAlmostEqual(playlist.duration, 8.0)
        self.assertTrue(playlist.segments[0].key_uri.endswith("/key.bin"))

    def test_master_variant(self):
        master = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360
low.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720
high.m3u8
"""
        playlist = parse_playlist(master, "http://x/master.m3u8")
        self.assertTrue(playlist.is_master)
        self.assertEqual(pick_variant(playlist).uri, "http://x/high.m3u8")

    def test_attrs_keeps_commas_inside_quotes(self):
        # 引号内的逗号（CODECS / URI query）不能被当成属性分隔符
        from app.core.hls import _attrs

        attrs = _attrs('BANDWIDTH=2000000,CODECS="avc1.640028,mp4a.40.2",RESOLUTION=1280x720')
        self.assertEqual(attrs["CODECS"], "avc1.640028,mp4a.40.2")
        self.assertEqual(attrs["RESOLUTION"], "1280x720")

        # EXT-X-KEY 的 URI 里带逗号也能正确解析
        key = _attrs('METHOD=AES-128,URI="https://x.com/key?token=a,b"')
        self.assertEqual(key["URI"], "https://x.com/key?token=a,b")
        self.assertEqual(key["METHOD"], "AES-128")

    def test_attrs_unquoted_values(self):
        from app.core.hls import _attrs

        attrs = _attrs("BANDWIDTH=800000,RESOLUTION=640x360")
        self.assertEqual(attrs["BANDWIDTH"], "800000")
        self.assertEqual(attrs["RESOLUTION"], "640x360")

    def test_aes_roundtrip(self):
        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        key = bytes(range(16))
        iv = 9
        plain = b"ferry" * 1000
        padder = padding.PKCS7(128).padder()
        padded = padder.update(plain) + padder.finalize()
        enc = Cipher(algorithms.AES(key), modes.CBC(iv.to_bytes(16, "big"))).encryptor()
        cipher = enc.update(padded) + enc.finalize()
        self.assertEqual(decrypt(cipher, key, "", iv), plain)


class FeedTests(unittest.TestCase):
    RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
      <item><title>Ferry 新片 1080p</title><link>http://x/a.torrent</link>
        <guid>id-1</guid><enclosure url="http://x/a.torrent" length="123"/></item>
      <item><title>别的资源</title><link>http://x/b.bin</link><guid>id-2</guid></item>
    </channel></rss>"""

    ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
      <entry><title>Atom 条目</title><id>urn:1</id>
        <link rel="enclosure" href="http://x/c.bin" length="9"/></entry>
    </feed>"""

    def test_rss(self):
        items = parse_feed(self.RSS)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].uid, "id-1")
        self.assertEqual(items[0].download_url, "http://x/a.torrent")
        self.assertEqual(items[0].size, 123)

    def test_atom(self):
        items = parse_feed(self.ATOM)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].download_url, "http://x/c.bin")

    def test_keywords(self):
        self.assertTrue(match_keywords("Ferry 新片", "ferry，电影"))
        self.assertFalse(match_keywords("其他", "ferry"))
        self.assertTrue(match_keywords("任意", ""))


class CreatorTests(unittest.TestCase):
    def test_detect(self):
        self.assertEqual(detect_kind("magnet:?xt=urn:btih:abc"), "torrent")
        self.assertEqual(detect_kind("https://x/a.m3u8?token=1"), "hls")
        self.assertEqual(detect_kind("https://x/a.torrent"), "torrent")
        self.assertEqual(detect_kind("https://x/a.bin"), "http")

    def test_magnet_name(self):
        self.assertEqual(
            magnet_display_name("magnet:?xt=urn:btih:abc&dn=%E6%B5%8B%E8%AF%95"), "测试"
        )


class UpdaterTests(unittest.TestCase):
    def test_version_compare(self):
        self.assertTrue(updater._newer("2.2.1", "2.2.0"))
        self.assertTrue(updater._newer("2.10.0", "2.9.9"))
        self.assertTrue(updater._newer("v2.3.0", "2.2.0"))
        self.assertFalse(updater._newer("2.2", "2.2.0"))
        self.assertFalse(updater._newer("2.2.0.0", "2.2.0"))
        self.assertFalse(updater._newer("abc", "2.2.0"))

    def test_normalize(self):
        rows = updater.normalize_manifest({
            "version": "2.3.0", "url": "a.zip",
            "versions": [
                {"version": "2.1.0", "url": "b.zip"},
                {"version": "2.3.0", "url": "a.zip"},
                {"version": "2.10.0", "url": "c.zip"},
            ],
        })
        self.assertEqual([r["version"] for r in rows], ["2.10.0", "2.3.0", "2.1.0"])

    def test_resolve_keeps_sharecode(self):
        source = "https://host/manifest.json?sharecode=ABC"
        self.assertEqual(
            updater.resolve_url("ferry-2.3.0.zip", source),
            "https://host/ferry-2.3.0.zip?sharecode=ABC",
        )
        self.assertEqual(
            updater.resolve_url("https://cdn/x.zip", source), "https://cdn/x.zip"
        )

    def test_import_file_uri(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.json"
            path.write_text('{"version":"1.2.3","url":"x.zip"}', "utf-8")
            result = updater.import_source("file:///" + str(path).replace("\\", "/"))
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["latest"], "1.2.3")

    def test_apply_script_keeps_unicode_paths(self):
        import sys as _sys

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "含中文数据"
            stage = root / "update"
            payload = stage / "payload"
            app_dir = root / "程序目录"
            payload.mkdir(parents=True)
            app_dir.mkdir(parents=True)
            (payload / "Ferry.exe").write_bytes(b"new-exe")

            old_staging = updater.STAGING
            old_state = dict(updater.STATE)
            old_frozen = getattr(_sys, "frozen", None)
            old_exe = _sys.executable
            captured = {}

            class DummyPopen:
                def __init__(self, args, **kwargs):
                    captured["args"] = args
                    captured["kwargs"] = kwargs

            old_popen = updater.subprocess.Popen
            updater.STAGING = stage
            updater.STATE.update(stage="ready", sha256=None)
            _sys.frozen = True
            _sys.executable = str(app_dir / "Ferry.exe")
            updater.subprocess.Popen = DummyPopen
            try:
                result = updater.apply()
                self.assertEqual(result["stage"], "applying", result)
                self.assertEqual(captured["args"][0], "powershell")
                script = stage / "apply.ps1"
                self.assertTrue(script.exists())
                text = script.read_text("utf-8-sig")
                self.assertIn(str(payload), text)
                self.assertIn(str(app_dir), text)
                self.assertIn("含中文数据", text)
                self.assertIn("-LiteralPath", text)
                self.assertFalse((stage / "apply.cmd").exists())
            finally:
                updater.subprocess.Popen = old_popen
                updater.STAGING = old_staging
                updater.STATE.clear()
                updater.STATE.update(old_state)
                _sys.executable = old_exe
                if old_frozen is None:
                    del _sys.frozen
                else:
                    _sys.frozen = old_frozen

    def test_extract_rejects_zip_slip(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "stage"
            stage.mkdir()
            archive_path = stage / "update.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("../evil.txt", b"x")
                archive.writestr("Ferry.exe", b"y")
            old = updater.STAGING
            updater.STAGING = stage
            try:
                with self.assertRaises(ValueError):
                    updater._extract(archive_path)
                self.assertFalse((Path(tmp) / "evil.txt").exists())
            finally:
                updater.STAGING = old

    def test_download_resumes_after_read_error(self):
        import hashlib
        import io
        import httpx

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("Ferry.exe", b"ferry-binary-payload-" * 100)
        full = buf.getvalue()
        digest = hashlib.sha256(full).hexdigest()
        split = len(full) // 2
        seen_ranges: list[str | None] = []

        class FakeStream:
            def __init__(self, status_code, headers, chunks, fail_mid=False):
                self.status_code = status_code
                self.headers = headers
                self._chunks = chunks
                self._fail_mid = fail_mid
                self.request = httpx.Request("GET", "https://example.com/ferry.zip")

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_a):
                return False

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise httpx.HTTPStatusError("err", request=self.request, response=self)

            async def aiter_bytes(self, _size):
                yield self._chunks
                if self._fail_mid:
                    raise httpx.ReadError("simulated tcp drop")

        class FakeClient:
            def stream(self, _method, _url, *, headers=None, **_kwargs):
                rng = (headers or {}).get("Range")
                seen_ranges.append(rng)
                if rng is None:
                    return FakeStream(200, {"content-length": str(len(full))}, full[:split], fail_mid=True)
                self.assert_range = rng
                return FakeStream(206, {"content-length": str(len(full) - split)}, full[split:], fail_mid=False)

        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "stage"
            old_staging = updater.STAGING
            old_state = dict(updater.STATE)
            updater.STAGING = stage
            updater.STATE.update(
                stage="available",
                target="9.9.9",
                latest="9.9.9",
                url="https://example.com/ferry.zip",
                sha256=digest,
                size=len(full),
                versions=[{"version": "9.9.9", "url": "https://example.com/ferry.zip", "sha256": digest, "size": len(full)}],
            )
            try:
                res = asyncio.run(updater.download(FakeClient()))
                self.assertEqual(res["stage"], "ready", res)
                self.assertEqual(res["progress"], 100)
                self.assertEqual(seen_ranges, [None, f"bytes={split}-"])
                self.assertTrue((stage / "payload" / "Ferry.exe").is_file())
            finally:
                updater.STAGING = old_staging
                updater.STATE.clear()
                updater.STATE.update(old_state)


class EngineResumeTests(unittest.IsolatedAsyncioTestCase):
    async def test_resume_invokes_task_resume(self):
        from app.core.engine import Engine

        class Settings:
            def get(self, key):
                return 3

            def all(self):
                return {"global_speed_limit": 0}

        class Repo:
            pass

        class Subs:
            pass

        class FakeTask:
            status = "paused"
            error = "boom"
            resumed = False

            def resume(self):
                self.resumed = True
                self.status = "queued"

        engine = Engine(Repo(), Settings(), Subs())
        task = FakeTask()
        engine._tasks["t"] = task
        await engine.resume("t")
        self.assertTrue(task.resumed)
        self.assertIsNone(task.error)
        self.assertEqual(task.status, "queued")


class FakeRepo:
    def __init__(self):
        self.updates: dict = {}

    def update(self, task_id, **fields):
        self.updates.setdefault(task_id, {}).update(fields)


class FakeTorrentEngine:
    def __init__(self, states):
        self.states = list(states)
        self.added = False
        self.paused = False

    def status(self, task_id):
        if not self.added:
            return None
        return self.states.pop(0) if self.states else self.last

    def add_magnet(self, task_id, magnet, save_path, settings):
        self.added = True
        self.last = {
            "progress": 1.0, "total": 100, "done": 100, "rate": 0,
            "upload_rate": 0, "peers": 0, "seeds": 0, "name": "done.bin",
            "has_metadata": True, "finished": True, "files": 1, "state": "seeding",
        }

    def pause(self, task_id):
        self.paused = True

    def resume(self, task_id):
        pass

    def remove(self, task_id, delete_files=False):
        pass


class TorrentTaskTests(unittest.TestCase):
    def test_runs_to_done_and_sanitizes_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "_evil.bin").write_bytes(b"x" * 100)
            record = {
                "id": "bt-test", "url": "magnet:?xt=urn:btih:abc", "filename": "seed",
                "directory": tmp, "total": 0, "connections": 0, "status": "queued",
                "created_at": 1.0,
            }
            engine = FakeTorrentEngine([
                {"progress": 0.5, "total": 100, "done": 50, "rate": 10,
                 "upload_rate": 0, "peers": 2, "seeds": 1, "name": "../evil.bin",
                 "has_metadata": True, "finished": False, "files": 1, "state": "downloading"},
                {"progress": 1.0, "total": 100, "done": 100, "rate": 0,
                 "upload_rate": 0, "peers": 0, "seeds": 1, "name": "../evil.bin",
                 "has_metadata": True, "finished": True, "files": 1, "state": "seeding"},
            ])
            repo = FakeRepo()
            task = TorrentTask(
                record, torrent_engine=engine, repo=repo,
                settings={"task_speed_limit": 0, "user_agent": "UA", "open_folder_when_done": False},
                global_limiter=None,
            )
            task._client = None

            async def run():
                task.start()
                await task.run_to_end()

            asyncio.run(run())
            self.assertEqual(task.status, "done", task.error)
            self.assertEqual(task.downloaded, 100)
            self.assertNotIn("/", task.filename)
            self.assertNotIn("\\", task.filename)
            self.assertEqual(task.final_path, directory / task.filename)
            self.assertTrue(engine.paused)


class HlsOptionalCryptoTests(unittest.TestCase):
    """cryptography 缺失时，hls 模块必须仍可导入，只在实际解密时报可读错误。"""

    def test_import_and_clear_error_without_cryptography(self):
        import builtins
        import importlib

        import app.core.hls as hls

        real_import = builtins.__import__

        def blocked(name, *args, **kwargs):
            if name.startswith("cryptography"):
                raise ImportError("No module named 'cryptography.hazmat.bindings._rust'")
            return real_import(name, *args, **kwargs)

        builtins.__import__ = blocked
        try:
            importlib.reload(hls)  # 顶层不再导入 cryptography，重载应成功
            with self.assertRaises(Exception) as ctx:
                hls.decrypt(b"0123456789abcdef", b"k" * 16, "", 0)
            self.assertIn("解密组件", str(ctx.exception))
        finally:
            builtins.__import__ = real_import
            importlib.reload(hls)  # 恢复可用状态，避免影响其他用例


class DatabaseMigrationTests(unittest.TestCase):
    """旧库缺列时 _migrate 必须自动补列，否则 SELECT/INSERT 直接崩。"""

    def test_subscriptions_missing_seen_column_gets_migrated(self):
        import sqlite3

        from app.store.db import Database
        from app.store.repo import SubscriptionRepo

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            # 模拟「旧版」subscriptions 表：没有 seen 列。
            conn = sqlite3.connect(str(path))
            conn.execute(
                "CREATE TABLE subscriptions ("
                "id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL, "
                "directory TEXT NOT NULL, keywords TEXT NOT NULL DEFAULT '', "
                "interval_min INTEGER NOT NULL DEFAULT 30, enabled INTEGER NOT NULL DEFAULT 1, "
                "last_check REAL, created_at REAL NOT NULL)"
            )
            conn.commit()
            conn.close()

            # Database 初始化应补齐 seen 列，且后续 create/list 不崩。
            db = Database(path)
            repo = SubscriptionRepo(db)
            sub = repo.create({"url": "http://example.com/feed", "directory": tmp})
            self.assertEqual(sub["seen"], [])
            self.assertEqual(len(repo.list()), 1)
            db.close()

    def test_tasks_missing_new_columns_get_migrated(self):
        import sqlite3

        from app.store.db import Database

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old_tasks.db"
            conn = sqlite3.connect(str(path))
            conn.execute(
                "CREATE TABLE tasks ("
                "id TEXT PRIMARY KEY, url TEXT NOT NULL, mirrors TEXT NOT NULL DEFAULT '[]', "
                "filename TEXT NOT NULL, directory TEXT NOT NULL, "
                "total INTEGER NOT NULL DEFAULT 0, downloaded INTEGER NOT NULL DEFAULT 0, "
                "status TEXT NOT NULL DEFAULT 'queued', connections INTEGER NOT NULL DEFAULT 8, "
                "headers TEXT NOT NULL DEFAULT '{}', checksum_type TEXT, checksum TEXT, "
                "etag TEXT, last_modified TEXT, content_type TEXT, "
                "created_at REAL NOT NULL, updated_at REAL NOT NULL, finished_at REAL)"
            )
            conn.commit()
            conn.close()

            db = Database(path)
            cols = {r["name"] for r in db.query("PRAGMA table_info(tasks)")}
            self.assertIn("ranges", cols)
            self.assertIn("kind", cols)
            self.assertIn("meta", cols)
            db.close()


class EngineBatchAndTaskControlsTests(unittest.TestCase):
    def test_per_task_speed_limit_overrides_global_default(self):
        from app.core.base_task import BaseTask
        from app.core.throttle import RateLimiter

        repo = FakeRepo()
        record = {
            "id": "t-limit",
            "url": "https://example.com/a.bin",
            "filename": "a.bin",
            "directory": str(Path.cwd()),
            "total": 1000,
            "status": "paused",
            "meta": {},
        }
        task = BaseTask(
            record,
            repo=repo,  # type: ignore[arg-type]
            settings={"task_speed_limit": 512},
            global_limiter=RateLimiter(0),
        )
        self.assertIsNone(task.speed_limit)
        self.assertEqual(task.snapshot()["speed_limit"], None)
        self.assertFalse(task._slow.unlimited)

        task.set_speed_limit(2048)
        self.assertEqual(task.speed_limit, 2048)
        self.assertEqual(task.snapshot()["speed_limit"], 2048)
        # 全局 task_speed_limit 变化不应覆盖已显式设置的单任务限速
        task.apply_settings({"task_speed_limit": 128})
        self.assertEqual(task.speed_limit, 2048)
        self.assertEqual(int(task._slow.rate), 2048 * 1024)

        # 重置回跟随全局
        task.set_speed_limit(None)
        self.assertIsNone(task.speed_limit)
        self.assertEqual(int(task._slow.rate), 128 * 1024)

    def test_batch_ops_and_hot_proxy_reload(self):
        from app.core.engine import Engine
        from app.store.db import Database
        from app.store.repo import SettingsRepo, SubscriptionRepo, TaskRepo

        async def scenario():
            with tempfile.TemporaryDirectory() as tmp:
                db = Database(Path(tmp) / "batch.db")
                try:
                    t_repo = TaskRepo(db)
                    s_repo = SettingsRepo(db)
                    sub_repo = SubscriptionRepo(db)
                    engine = Engine(t_repo, s_repo, sub_repo)
                    await engine.start()
                    try:
                        r1 = t_repo.create({"url": "https://ex/1.bin", "filename": "1.bin", "directory": tmp, "status": "paused"})
                        r2 = t_repo.create({"url": "https://ex/2.bin", "filename": "2.bin", "directory": tmp, "status": "error"})
                        r3 = t_repo.create({"url": "https://ex/3.bin", "filename": "3.bin", "directory": tmp, "status": "done"})
                        engine._tasks[r1["id"]] = engine._build(r1)
                        engine._tasks[r2["id"]] = engine._build(r2)
                        engine._tasks[r3["id"]] = engine._build(r3)
                        engine._tasks[r2["id"]].status = "error"
                        engine._tasks[r3["id"]].status = "done"

                        # retry_failed 只重试失败任务
                        retried = await engine.retry_failed()
                        self.assertEqual(retried, 1)
                        self.assertEqual(engine.get(r2["id"]).status, "queued")

                        # pause_all 暂停所有活动/排队任务
                        paused = await engine.pause_all()
                        self.assertGreaterEqual(paused, 1)
                        self.assertEqual(engine.get(r2["id"]).status, "paused")

                        # clear_done 仅清理已完成任务
                        cleared = engine.clear_done(delete_files=False)
                        self.assertEqual(cleared, 1)
                        self.assertIsNone(engine.get(r3["id"]))
                        self.assertIsNotNone(engine.get(r1["id"]))

                        # 代理热切换：客户端实例应替换
                        old_client = engine.client
                        s_repo.patch({"proxy": "http://127.0.0.1:7890"})
                        reloaded = await engine.reload_client_if_needed()
                        self.assertTrue(reloaded)
                        self.assertIsNot(engine.client, old_client)
                        self.assertIs(engine.get(r1["id"])._client, engine.client)

                        # 未变更时不应重复重建
                        self.assertFalse(await engine.reload_client_if_needed())
                    finally:
                        await engine.stop()
                finally:
                    db.close()

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main(verbosity=2)
