"""直链与 HLS 的离线回归，所有读写都落在临时目录。"""
from __future__ import annotations

import asyncio
import errno
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from app.core import manifest
from app.core.errors import DownloadError
from app.core.hls_task import HlsTask
from app.core.http_task import HttpTask
from app.core.probe import probe_url
from app.core.segment import Segment
from app.core.throttle import ChainLimiter, RateLimiter
from app.core.worker import CHUNK, fetch_segment

URL = "https://example.invalid/file"


class Interrupted(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"A" * CHUNK
        raise httpx.ReadError("simulated disconnect")


class TransferTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.part = self.root / "segment.bin"
        self.gains = []

    def client(self, handler):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(client.aclose)
        return client

    async def fetch(self, handler, segment, attempts=1):
        await fetch_segment(
            client=self.client(handler), segment=segment, part_path=self.part, urls=[URL],
            headers={}, limiter=ChainLimiter(), stop=asyncio.Event(),
            on_gain=self.gains.append, max_rounds=attempts,
        )

    def task(self, handler, total, **settings):
        task = HttpTask(
            {"id": "offline", "url": URL, "filename": "result.bin", "directory": str(self.root),
             "total": total, "connections": 1},
            repo=Mock(), settings=settings, global_limiter=RateLimiter(), client=self.client(handler),
        )
        task.workspace = self.root / "work"
        return task

    async def test_retry_uses_actual_written_offset_and_preserves_payload(self):
        data = b"A" * CHUNK + b"B" * CHUNK
        ranges = []

        def reply(request):
            ranges.append(request.headers["Range"])
            start = int(ranges[-1].split("=")[1].split("-")[0])
            headers = {"Content-Range": f"bytes {start}-{len(data)-1}/{len(data)}"}
            if len(ranges) == 1:
                return httpx.Response(206, headers=headers, stream=Interrupted())
            return httpx.Response(206, headers=headers, content=data[start:])

        await self.fetch(reply, Segment(0, 0, len(data) - 1), attempts=2)
        self.assertEqual(self.part.read_bytes(), data)
        self.assertEqual(ranges, [f"bytes=0-{len(data)-1}", f"bytes={CHUNK}-{len(data)-1}"])
        self.assertEqual(sum(self.gains), len(data))

    async def test_wrong_offset_rejected_before_append(self):
        self.part.write_bytes(b"AB")
        for value in ("bytes 0-1/4", "bytes 2-4/5", "bytes 2-3/3", ""):
            with self.subTest(value=value), self.assertRaises(DownloadError):
                await self.fetch(lambda _: httpx.Response(
                    206, headers={"Content-Range": value}, content=b"CD"
                ), Segment(0, 0, 3))
            self.assertEqual(self.part.read_bytes(), b"AB")

    async def test_repeated_segment_with_correct_total_cannot_publish_wrong_bytes(self):
        def reply(request):
            return httpx.Response(206, headers={"Content-Range": "bytes 0-3/4"}, content=b"ABCD")

        task = self.task(reply, 4)
        dup = Segment(0, 0, 1)
        manifest.save_manifest(task.workspace, manifest.Manifest(4, None, [dup, dup]))
        (task.workspace / dup.part_name).write_bytes(b"AB")
        await task.start()
        self.assertEqual(task.status, "done", task.error)
        self.assertEqual(task.final_path.read_bytes(), b"ABCD")

    async def test_invalid_manifest_is_never_reused(self):
        path = self.root / manifest.MANIFEST_NAME
        for segments in ([], [Segment(0, 1, 3)], [Segment(1, 0, 3)], [Segment(0, 0, 2)],
                         [Segment(0, 0, 1), Segment(1, 1, 3)], [Segment(0, 0, None), Segment(1, 2, 3)]):
            with self.subTest(segments=segments):
                manifest.save_manifest(self.root, manifest.Manifest(4, None, segments))
                self.assertIsNone(manifest.load_manifest(self.root))
        for raw in ("null", "[]", "[" * 1500, json.dumps({
            "version": 1, "total": 4, "segments": [{"index": 0, "start": 0, "end": "3"}],
        })):
            with self.subTest(raw=raw[:12]):
                path.write_text(raw, encoding="utf-8")
                self.assertIsNone(manifest.load_manifest(self.root))

    async def test_locked_stale_part_is_never_reused_after_reset(self):
        task = self.task(lambda _: self.fail("清理失败时不应下载"), 4)
        task.workspace.mkdir()
        stale = task.workspace / "seg-0000.bin"
        stale.write_bytes(b"OLD!")
        with patch.object(manifest, "remove_dir"):
            await task.start()
        self.assertEqual(task.status, "error")
        self.assertFalse((self.root / task.filename).exists())
        self.assertEqual(stale.read_bytes(), b"OLD!")

    async def test_valid_manifest_preserves_completed_parts_and_resume_offset(self):
        requests = []

        def reply(request):
            requests.append(request.headers["Range"])
            return httpx.Response(206, headers={"Content-Range": "bytes 3-3/4"}, content=b"D")

        task = self.task(reply, 4)
        segments = [Segment(0, 0, 1), Segment(1, 2, 3)]
        manifest.save_manifest(task.workspace, manifest.Manifest(4, None, segments))
        for seg, content in zip(segments, (b"AB", b"C")):
            (task.workspace / seg.part_name).write_bytes(content)
        await task.start()
        self.assertEqual(task.status, "done", task.error)
        self.assertEqual(requests, ["bytes=3-3"])
        self.assertEqual(task.final_path.read_bytes(), b"ABCD")

    async def test_full_disk_fails_immediately_without_network_retries(self):
        self.part.write_bytes(b"AB")
        with patch("app.core.worker._stream_once", side_effect=OSError(errno.ENOSPC, "disk full")) as stream, \
                patch("app.core.worker.asyncio.sleep") as sleep:
            with self.assertRaisesRegex(DownloadError, "空间不足"):
                await self.fetch(lambda _: self.fail("不能访问网络"), Segment(0, 0, 3), attempts=3)
            self.assertEqual(stream.await_count, 1)
            sleep.assert_not_awaited()
        self.assertEqual(self.part.read_bytes(), b"AB")

    async def test_ignored_resume_discards_old_progress(self):
        self.part.write_bytes(b"old")
        await self.fetch(lambda _: httpx.Response(200, content=b"fresh"), Segment(0, 0, None))
        self.assertEqual(self.part.read_bytes(), b"fresh")
        self.assertEqual(3 + sum(self.gains), 5)

    async def test_unknown_total_is_not_probe_sample_length(self):
        client = self.client(lambda _: httpx.Response(
            206, headers={"Content-Range": "bytes 0-2/*"}, content=b"abc"
        ))
        info = await probe_url(client, URL, {})
        self.assertTrue(info.ok)
        self.assertEqual(info.total, 0)

    async def test_range_fallback_uses_plain_get_and_checks_size(self):
        requests = []

        def reply(request):
            requests.append(request.headers.get("Range"))
            return httpx.Response(200, content=b"test")

        task = self.task(reply, 4)
        task.start()
        await task.run_to_end()
        self.assertEqual(task.status, "done", task.error)
        self.assertEqual(requests, ["bytes=0-3", None])
        self.assertEqual(task.final_path.read_bytes(), b"test")

    async def test_pause_while_limited_stops_workers(self):
        sent = asyncio.Event()

        def reply(request):
            sent.set()
            return httpx.Response(206, headers={"Content-Range": f"bytes 0-{CHUNK-1}/{CHUNK}"},
                                  content=b"Z" * CHUNK)

        task = self.task(reply, CHUNK, task_speed_limit=1)
        task.start()
        await asyncio.wait_for(sent.wait(), 2)
        pause = asyncio.create_task(task.pause())
        done, _ = await asyncio.wait([pause], timeout=1)
        if not done:
            pause.cancel()
            await asyncio.gather(pause, return_exceptions=True)
            self.fail("暂停没有中断限速等待")
        await pause
        self.assertEqual(task.status, "paused")
        self.assertEqual(task.downloaded, CHUNK)

    async def test_parallel_merges_do_not_share_partial_or_final_file(self):
        sentinel = self.root / "result.bin.part"
        sentinel.write_bytes(b"user data")
        tasks = []
        for index, payload in enumerate((b"one", b"two")):
            def reply(request, body=payload):
                return httpx.Response(206, headers={"Content-Range": "bytes 0-2/3"}, content=body)

            task = self.task(reply, 3)
            task.workspace = self.root / f"workspace-{index}"
            tasks.append(task)
            task.start()
        await asyncio.gather(*(task.run_to_end() for task in tasks))
        self.assertEqual(sentinel.read_bytes(), b"user data")
        self.assertEqual([t.status for t in tasks], ["done", "done"])
        self.assertEqual({t.final_path.read_bytes() for t in tasks}, {b"one", b"two"})
        self.assertEqual({t.filename for t in tasks}, {"result.bin", "result (1).bin"})

    async def test_hls_preserves_an_existing_partial(self):
        def reply(request):
            if request.url.path.endswith(".m3u8"):
                return httpx.Response(200, text="#EXTM3U\n#EXTINF:1,\nclip.ts\n#EXT-X-ENDLIST\n")
            return httpx.Response(200, content=b"media")

        sentinel = self.root / "clip.ts.part"
        sentinel.write_bytes(b"other")
        task = HlsTask(
            {"id": "hls", "url": URL + ".m3u8", "filename": "clip.ts", "directory": str(self.root)},
            repo=Mock(), settings={}, global_limiter=RateLimiter(), client=self.client(reply),
        )
        task.workspace = self.root / "hls-work"
        task.start()
        await task.run_to_end()
        self.assertEqual(task.status, "done", task.error)
        self.assertEqual(task.final_path.read_bytes(), b"media")
        self.assertEqual(sentinel.read_bytes(), b"other")

    async def test_single_stream_does_not_accept_truncated_file(self):
        task = self.task(lambda _: httpx.Response(200, content=b"abc"), 5)
        task.ranges = False
        task.start()
        await task.run_to_end()
        self.assertEqual(task.status, "error")
        self.assertFalse((self.root / task.filename).exists())


if __name__ == "__main__":
    unittest.main()
