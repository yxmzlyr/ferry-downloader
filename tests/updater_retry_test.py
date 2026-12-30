"""更新链路健壮性测试：重试、错误映射、状态守卫、校验快照。"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("FERRY_DATA_DIR", str(ROOT / "tests" / "_unit_data"))
os.environ.setdefault("FERRY_TEST_MODE", "1")

import sys

sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from app.core import updater  # noqa: E402

MANIFEST = {"version": "9.9.9", "url": "ferry-9.9.9.zip", "sha256": "abc", "size": 10}


def run(coro):
    return asyncio.run(coro)


class RetryTests(unittest.TestCase):
    def setUp(self) -> None:
        updater.STATE.update(stage="idle", error=None, latest=None, versions=[])

    def test_retries_502_then_succeeds(self) -> None:
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            if len(calls) < 3:
                return httpx.Response(502, text="<html>bad gateway</html>")
            return httpx.Response(200, json=MANIFEST)

        async def scenario():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await updater.check("https://example.test/manifest.json", client)

        state = run(scenario())
        self.assertEqual(len(calls), 3, "应当重试到第 3 次成功")
        self.assertEqual(state["stage"], "available")
        self.assertEqual(state["latest"], "9.9.9")

    def test_does_not_retry_404(self) -> None:
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return httpx.Response(404, text="not found")

        async def scenario():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await updater.check("https://example.test/none.json", client)

        state = run(scenario())
        self.assertEqual(len(calls), 1, "4xx 不应重试")
        self.assertIn("404", state["error"])
        self.assertIn("manifest", state["error"])

    def test_redirect_checks_each_destination_once_and_decodes_gzip(self) -> None:
        source = "https://example.test/start"
        target = "https://example.test/manifest.json"
        body = json.dumps(MANIFEST).encode()

        def handler(request):
            if str(request.url) == source:
                return httpx.Response(302, headers={"location": "/manifest.json"})
            return httpx.Response(200, content=gzip.compress(body), headers={"Content-Encoding": "gzip"})

        async def scenario():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                with patch.object(updater, "validate_public_http_url", side_effect=lambda url: url) as validate:
                    response = await updater._get_with_retry(client, source)
                    self.assertEqual([call.args[0] for call in validate.await_args_list], [source, target])
                    self.assertEqual(response.json(), MANIFEST)
                    self.assertEqual(int(response.headers["content-length"]), len(body))

        run(scenario())

    def test_mirror_failure_switches_to_next_source(self) -> None:
        calls = []

        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(503) if len(calls) == 1 else httpx.Response(200, json=MANIFEST)

        async def scenario():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await updater.check("https://raw.githubusercontent.com/example/ferry/main/manifest.json", client)

        state = run(scenario())
        self.assertEqual(state["stage"], "available")
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(calls[0], calls[1])

    def test_gateway_error_is_readable(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(502, text="<html>bad gateway</html>")

        async def scenario():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await updater.check("https://example.test/manifest.json", client)

        state = run(scenario())
        self.assertIn("网关 502", state["error"])
        self.assertIn("后端不可用", state["error"])

    def test_html_200_reports_not_manifest(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>请先登录</html>", headers={"content-type": "text/html"})

        async def scenario():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await updater.check("https://example.test/manifest.json", client)

        state = run(scenario())
        self.assertIn("不是 JSON 清单", state["error"])
        self.assertIn("text/html", state["error"])

    def test_check_does_not_clobber_downloading(self) -> None:
        updater.STATE.update(stage="downloading", progress=40)

        async def scenario():
            async with httpx.AsyncClient() as client:
                return await updater.check("https://example.test/manifest.json", client)

        state = run(scenario())
        self.assertEqual(state["stage"], "downloading", "下载中不应被检查改写")
        self.assertEqual(state["progress"], 40)
        self.assertIn("正在下载", state["error"])


class VerifySnapshotTests(unittest.TestCase):
    def test_verify_uses_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "update.zip"
            target.write_bytes(b"payload")
            digest = hashlib.sha256(b"payload").hexdigest()

            # 全局状态被改成别的包，快照仍指向正确值 → 应该通过
            updater.STATE.update(sha256="deadbeef")
            updater._PENDING_SHA.update(sha256=digest, version="9.9.9")
            updater._verify(target)  # 不抛异常即通过

            updater._PENDING_SHA.update(sha256="deadbeef")
            with self.assertRaises(ValueError):
                updater._verify(target)


if __name__ == "__main__":
    unittest.main()
