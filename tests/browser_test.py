"""浏览器下载任务测试（mock browser_dl，不拉真实浏览器）。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from app.core import browser_task
from app.core.browser_task import BrowserTask
from app.core.throttle import RateLimiter


def _make(tmp: str) -> BrowserTask:
    record = {
        "id": "b1", "url": "https://x.com/abc", "filename": "file.zip",
        "directory": tmp, "status": "queued", "total": 0,
        "connections": 0, "headers": {}, "mirrors": [],
    }
    return BrowserTask(record, repo=mock.Mock(), settings={}, global_limiter=RateLimiter(0))


class BrowserTaskTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_success(self):
        tmp = tempfile.mkdtemp()

        async def fake_download(url, target, **kwargs):
            Path(target).parent.mkdir(parents=True, exist_ok=True)
            Path(target).write_bytes(b"hello")
            kwargs.get("on_progress", lambda _n: None)(5)
            return True, "file.zip"

        with mock.patch.object(browser_task.browser_dl, "download", side_effect=fake_download):
            task = _make(tmp)
            await task._run()

        self.assertEqual(task.status, "done")
        self.assertEqual(task.total, 5)
        self.assertEqual(task._downloaded, 5)
        self.assertEqual(task.final_path, Path(tmp) / "file.zip")

    async def test_run_failure_sets_error(self):
        tmp = tempfile.mkdtemp()

        with mock.patch.object(
            browser_task.browser_dl, "download",
            new=mock.AsyncMock(return_value=(False, "浏览器不可用")),
        ):
            task = _make(tmp)
            await task._run()

        self.assertEqual(task.status, "error")
        self.assertIn("浏览器不可用", task.error)


if __name__ == "__main__":
    unittest.main(verbosity=2)
