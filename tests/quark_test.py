"""夸克网盘模块的离线单元测试：分页展开、批量转存直链、扫码登录换 Cookie（全部走 MockTransport）。"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from app.core import quark  # noqa: E402


def _mock_transport(state: dict):
    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        params = dict(request.url.params)
        if state.get("timeout_qr") and path.endswith("/getTokenForQrcodeLogin"):
            raise httpx.ConnectTimeout("", request=request)
        if path.endswith("/getTokenForQrcodeLogin"):
            return httpx.Response(200, json={"status": 2000000, "data": {"members": {"token": "qr-token"}}})
        if path.endswith("/getServiceTicketByQrcodeToken"):
            state.setdefault("polls", []).append(params.get("token"))
            if not state.get("scanned"):
                return httpx.Response(200, json={"status": 50004001, "message": "wait"})
            return httpx.Response(200, json={"status": 2000000, "message": "ok", "data": {"members": {"service_ticket": "ticket-1"}}})
        if path.endswith("/account/info"):
            return httpx.Response(
                200,
                json={"code": 0, "status": 200, "data": {"nickname": "测试用户"}},
                headers=[
                    ("set-cookie", "__pus=pus1; Path=/; Domain=.quark.cn; HttpOnly"),
                    ("set-cookie", "__puus=puus1; Path=/; Domain=.quark.cn; HttpOnly"),
                    ("set-cookie", "__kps=kps1; Path=/; Domain=.quark.cn"),
                ],
            )
        if path.endswith("/share/sharepage/token"):
            state["passcode"] = request.content.decode("utf-8")
            return httpx.Response(200, json={"code": 0, "status": 200, "data": {"stoken": "stoken-1", "title": "我的分享"}})
        if path.endswith("/share/sharepage/detail"):
            fid = params.get("pdir_fid", "0")
            state.setdefault("dirs", []).append((fid, params.get("_page")))
            if fid == "0":
                items = [{"fid": "dir1", "file_name": "文件夹A", "dir": True, "file_type": 0, "pdir_fid": "root"}]
            elif fid == "dir1":
                items = [
                    {"fid": "f1", "file_name": "a.txt", "dir": False, "file_type": 1, "size": 10, "share_fid_token": "t1", "pdir_fid": "dir1"},
                    {"fid": "f2", "file_name": "b.bin", "dir": False, "file_type": 1, "size": 20, "share_fid_token": "t2", "pdir_fid": "dir1"},
                ]
            elif fid == "dir2":
                items = [{"fid": "f3", "file_name": "深层.txt", "dir": False, "file_type": 1, "size": 30, "share_fid_token": "t3", "pdir_fid": "dir2"}]
            else:
                items = []
            return httpx.Response(200, json={"code": 0, "status": 200, "data": {"list": items}})
        if path.endswith("/share/sharepage/save"):
            payload = json.loads(request.content.decode("utf-8"))
            state.setdefault("saves", []).append(payload)
            tid = f"task-{len(state['saves'])}"
            state.setdefault("tasks", {})[tid] = [f"saved-{fid}" for fid in payload["fid_list"]]
            return httpx.Response(200, json={"code": 0, "status": 200, "data": {"task_id": tid}})
        if path.endswith("/task"):
            tid = params.get("task_id")
            return httpx.Response(200, json={"code": 0, "status": 200, "data": {"status": 2, "save_as": {"save_as_top_fids": state["tasks"].get(tid, [])}}})
        if path.endswith("/file/download"):
            payload = json.loads(request.content.decode("utf-8"))
            state.setdefault("download_requests", []).append(payload)
            if state.get("partial") and len(payload["fids"]) > 1:
                return httpx.Response(200, json={"code": 0, "data": []})
            return httpx.Response(200, json={"code": 0, "status": 200, "data": [{"fid": fid, "download_url": f"https://dl.example/{fid}?sig=1"} for fid in payload["fids"]]})
        return httpx.Response(404, json={"code": 404, "message": "not found"})

    async def rotate(request):
        response = await handler(request)
        if state.get("rotate") and request.url.host == "drive-pc.quark.cn":
            cookies = state.setdefault("cookies", [])
            cookies.append(request.headers["cookie"])
            step = len(cookies)
            response.headers.update([
                ("Set-Cookie", "ignored=1; Expires=Wed, 21 Oct 2037 07:28:00 GMT"),
                ("Set-Cookie", f"__pus=p{step}; Path=/"),
                ("Set-Cookie", f"__puus=u{step}; Path=/"),
            ])
        return response

    return httpx.MockTransport(rotate)


class QuarkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = {}
        self.transport = _mock_transport(self.state)
        self.client_calls = []

        def client(*args, **kwargs):
            self.client_calls.append(args[0] if args else kwargs.get("proxy"))
            return httpx.AsyncClient(transport=self.transport, headers=quark._BASE_HEADERS)

        self.patch = patch.object(quark, "_new_client", side_effect=client)
        self.proxy_patch = patch.object(
            quark, "effective_proxy", side_effect=lambda proxy=None: str(proxy or "").strip() or None
        )
        self.patch.start()
        self.proxy_patch.start()

    async def asyncTearDown(self):
        self.proxy_patch.stop()
        self.patch.stop()

    async def test_extract_params(self):
        pwd, code = quark._extract_share_params("https://pan.quark.cn/s/abc123?pwd=xyzw")
        self.assertEqual((pwd, code), ("abc123", "xyzw"))
        pwd2, code2 = quark._extract_share_params("https://pan.quark.cn/s/abc123", "1111")
        self.assertEqual((pwd2, code2), ("abc123", "1111"))

    async def test_list_share_maps_items(self):
        data = await quark.list_share("https://pan.quark.cn/s/abc123")
        self.assertEqual(data["title"], "我的分享")
        self.assertEqual(len(data["items"]), 1)
        self.assertTrue(data["items"][0]["is_dir"])
        self.assertEqual(data["items"][0]["parent_fid"], "0")

    async def test_expand_selection_recurses_folders_and_dedupes(self):
        expanded = await quark.expand_selection(
            "https://pan.quark.cn/s/abc123",
            None,
            [{"fid": "dir1", "parent_fid": "0", "is_dir": True}, {"fid": "f1", "parent_fid": "dir1", "is_dir": False}],
        )
        self.assertEqual(expanded["errors"], [])
        self.assertEqual([item["fid"] for item in expanded["files"]], ["f1", "f2"])
        self.assertEqual(expanded["files"][0]["parent_fid"], "dir1")

    async def test_expand_unknown_item_reports_error(self):
        expanded = await quark.expand_selection(
            "https://pan.quark.cn/s/abc123", None, [{"fid": "nope", "parent_fid": "0", "is_dir": False}]
        )
        self.assertEqual(expanded["files"], [])
        self.assertTrue(expanded["errors"])

    async def test_resolve_files_saves_groups_and_maps_urls(self):
        files = [
            {"fid": "f1", "name": "a.txt", "size": 10, "share_fid_token": "t1", "parent_fid": "dir1", "is_dir": False},
            {"fid": "f2", "name": "b.bin", "size": 20, "share_fid_token": "t2", "parent_fid": "dir1", "is_dir": False},
        ]
        result = await quark.resolve_files("__pus=1; __puus=2", "https://pan.quark.cn/s/abc123", None, files)
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(result["files"]), 2)
        self.assertEqual(result["files"][0]["url"], "https://dl.example/saved-f1?sig=1")
        self.assertEqual(result["files"][1]["saved_fid"], "saved-f2")
        self.assertEqual(len(self.state["saves"]), 1)
        self.assertEqual(self.state["saves"][0]["fid_list"], ["f1", "f2"])
        self.assertEqual(self.state["saves"][0]["pdir_fid"], "dir1")

    async def test_qr_login_flow_saves_cookie(self):
        start = await quark.start_qr_login()
        self.assertEqual(start["status"], "waiting")
        self.assertTrue(start["image"].startswith("data:image/svg+xml;base64,"))
        sid = start["session_id"]
        first = await quark.poll_qr_login(sid)
        self.assertEqual(first["status"], "waiting")
        self.state["scanned"] = True
        second = await quark.poll_qr_login(sid)
        self.assertEqual(second["status"], "success")
        session = quark._QR_SESSIONS[sid]
        self.assertIn("__pus=pus1", session["cookie"])
        self.assertIn("__puus=puus1", session["cookie"])
        self.assertNotIn("Cookie", second)
        third = await quark.poll_qr_login(sid)
        self.assertEqual(third["status"], "success")
        self.assertNotIn("cookie", third)

    async def test_qr_expired_marks_session(self):
        start = await quark.start_qr_login()
        sid = start["session_id"]
        quark._QR_SESSIONS[sid]["expires_at"] = 0
        result = await quark.poll_qr_login(sid)
        self.assertEqual(result["status"], "expired")

    async def test_effective_cookie_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cookies.txt"
            path.write_text("# Netscape HTTP Cookie File\n.quark.cn\tTRUE\t/\tTRUE\t0\t__puus\tfromfile\n", encoding="utf-8")
            cookie, source, error = await quark.effective_cookie({"quark_cookie": "", "cookie_file": str(path), "cookie_browser": "edge"})
            self.assertEqual((cookie, source, error), ("__puus=fromfile", "cookie_file", ""))
        cookie, source, error = await quark.effective_cookie({"quark_cookie": "__pus=stored"})
        self.assertEqual((cookie, source), ("__pus=stored", "settings"))

    async def test_resolve_quark_skips_direct_cdn(self):
        result = await quark.resolve_quark(None, "https://dl-pc.quark.cn/abc/file", {})
        self.assertIsNone(result)

    async def test_validate_cookie_success(self):
        ok, nickname, error = await quark.validate_cookie("__pus=1")
        self.assertTrue(ok)
        self.assertEqual(nickname, "测试用户")
        self.assertEqual(error, "")

    async def test_refresh_session_cookie_replaces_only_known_keys(self):
        cookie = "__pus=old_pus; __puus=old_puus; other=keep; __kp=old_kp"
        refreshed = quark.refresh_session_cookie(cookie, "__puus=new_puus; Path=/; Domain=.quark.cn; HttpOnly")
        self.assertIn("__puus=new_puus", refreshed)
        self.assertIn("__pus=old_pus", refreshed)  # 未出现在 Set-Cookie 里的键保持不变
        self.assertIn("other=keep", refreshed)
        self.assertIn("__kp=old_kp", refreshed)
        self.assertNotIn("old_puus", refreshed)

    async def test_refresh_session_cookie_ignores_unrelated_set_cookie(self):
        cookie = "__puus=old_puus; other=keep"
        refreshed = quark.refresh_session_cookie(cookie, "unrelated=1; Path=/")
        self.assertEqual(refreshed, cookie)

    async def test_resolve_files_returns_refreshed_cookie(self):
        self.state.update(rotate=True, partial=True)
        files = [{"fid": f"f{i}", "name": f"{i}.txt", "share_fid_token": f"t{i}"} for i in (1, 2)]
        result = await quark.resolve_files("__pus=p0; __puus=u0", "https://pan.quark.cn/s/abc123", None, files)
        self.assertEqual(self.state["cookies"], [f"__pus=p{i}; __puus=u{i}" for i in range(5)])
        self.assertEqual(result["cookie"], "__pus=p5; __puus=u5")
        self.assertEqual(result["files"][0]["url"], "https://dl.example/saved-f1?sig=1")

    async def test_direct_resolution_uses_last_cookie(self):
        self.state["rotate"] = True
        result = await quark.resolve_quark(None, "https://pan.quark.cn/s/abc123",
                                           {"X-Quark-Cookie": "__pus=p0; __puus=u0"})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.headers["Cookie"], "__pus=p3; __puus=u3")

    async def test_batch_uses_latest_cookie_without_overwriting_account_change(self):
        from app.api.quark import quark_download
        from app.core.engine import Engine
        from app.models import QuarkDownloadRequest
        from app.store.db import Database
        from app.store.repo import SettingsRepo, SubscriptionRepo, TaskRepo

        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "quark.db")
            settings = SettingsRepo(db)
            engine = Engine(TaskRepo(db), settings, SubscriptionRepo(db))
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(engine=engine)))
            payload = QuarkDownloadRequest(url="https://pan.quark.cn/s/abc123", directory=tmp,
                                           items=[{"fid": "f1", "parent_fid": "dir1"}], start=False)

            async def switch(*args, **kwargs):
                settings.patch({"quark_cookie": "__pus=other"})
                return {"cookie": "__pus=fresh", "files": [{"name": "a.txt", "url": "https://dl.example/f1"}]}

            try:
                settings.patch({"quark_cookie": "__pus=initial"})
                with patch.object(quark, "resolve_files", side_effect=switch):
                    result = await quark_download(request, payload)
                self.assertEqual(settings.get("quark_cookie"), "__pus=other")
                self.assertEqual(engine.repo.list()[0]["headers"]["Cookie"], "__pus=fresh")
                self.assertNotIn("__pus=", json.dumps(result))
            finally:
                await engine.stop()
                db.close()

    async def test_new_client_uses_explicit_or_detected_proxy(self):
        self.patch.stop()
        try:
            with patch.object(quark, "effective_proxy", return_value="http://127.0.0.1:7897") as detect, patch.object(
                quark.httpx, "AsyncClient"
            ) as client_cls:
                quark._new_client()
                self.assertEqual(client_cls.call_args.kwargs["proxy"], "http://127.0.0.1:7897")
                self.assertFalse(client_cls.call_args.kwargs["trust_env"])
                detect.assert_called_with(None)
            with patch.object(quark, "effective_proxy", side_effect=lambda p=None: p), patch.object(
                quark.httpx, "AsyncClient"
            ) as client_cls:
                quark._new_client("socks5://127.0.0.1:1080")
                self.assertEqual(client_cls.call_args.kwargs["proxy"], "socks5://127.0.0.1:1080")
        finally:
            self.patch.start()

    async def test_qr_login_reuses_proxy_for_start_poll_and_ticket(self):
        proxy = "http://127.0.0.1:7897"
        start = await quark.start_qr_login(proxy=proxy)
        self.assertEqual(quark._QR_SESSIONS[start["session_id"]]["proxy"], proxy)
        self.state["scanned"] = True
        result = await quark.poll_qr_login(start["session_id"])
        self.assertEqual(result["status"], "success")
        self.assertEqual(self.client_calls, [proxy, proxy, proxy])

    async def test_qr_connect_timeout_has_actionable_proxy_hint(self):
        self.state["timeout_qr"] = True
        with self.assertRaises(quark.QuarkError) as ctx:
            await quark.start_qr_login(proxy="http://127.0.0.1:7897")
        message = str(ctx.exception)
        self.assertIn("获取夸克登录二维码失败：连接超时", message)
        self.assertIn("切换代理节点", message)
        self.assertIn("ConnectTimeout", message)
        self.assertNotIn("ConnectTimeout: ）", message)

    async def test_list_share_forwards_proxy(self):
        await quark.list_share("https://pan.quark.cn/s/abc123", proxy="http://127.0.0.1:7897")
        self.assertEqual(self.client_calls, ["http://127.0.0.1:7897"])


if __name__ == "__main__":
    unittest.main()
