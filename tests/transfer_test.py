"""直链与 HLS 的离线回归，所有读写都落在临时目录。"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from app.core.errors import DownloadError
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


if __name__ == "__main__":
    unittest.main()
