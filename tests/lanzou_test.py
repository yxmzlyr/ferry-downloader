"""蓝奏云解析器测试：acw_sc__v2 算法 + 解析流程（mock 网络）。

不依赖真实网络：用 FakeClient 按 URL 路由返回预设响应，验证解析逻辑本身。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from app.core import lanzou  # noqa: E402


class FakeResp:
    def __init__(self, text: str = "", json_data=None, content_type: str = "text/html", url: str = ""):
        self.text = text
        self._json = json_data
        self.headers = httpx.Headers({"content-type": content_type})
        self.url = url

    def json(self):
        return self._json


class FakeClient:
    """按 URL 前缀路由；未匹配的 URL 记录到 calls。"""

    def __init__(self, routes: dict[str, FakeResp]):
        self.routes = routes
        self.calls: list[tuple[str, str]] = []

    async def get(self, url: str, **kwargs):
        self.calls.append(("GET", url))
        for prefix, resp in self.routes.items():
            if url.startswith(prefix):
                return resp
        return FakeResp(text="<html>not found</html>")

    async def post(self, url: str, **kwargs):
        self.calls.append(("POST", url))
        for prefix, resp in self.routes.items():
            if url.startswith(prefix):
                return resp
        return FakeResp(text="<html>not found</html>")


H = {"User-Agent": "UA"}


class AcwScV2Tests(unittest.TestCase):
    def test_known_pairs(self):
        pairs = [
            ("274E1264B626E35EEB058EECE01149F3496502CE", "664c59426b8a81e8e837ca070833106ec6c19310"),
            ("1E987DF6FAB8DA5934199836B456014D6CB712C7", "6b067e72af911585bbcec5c599d788f81016c2f2"),
        ]
        for arg1, expect in pairs:
            self.assertEqual(lanzou.acw_sc_v2(arg1), expect)


class ResolveTests(unittest.IsolatedAsyncioTestCase):
    async def test_file_page_direct(self):
        fn_html = (
            "var ajaxdata = 'K2J2'; var wp_sign = 'VTNVawEwATAD';"
            "var domain1 = 'https://apifile.woozooo.com/ajaxfile.php?file=332995915';"
        )
        client = FakeClient({
            "https://wwals.lanzouw.com/abc": FakeResp(text='<iframe src="/fn?tok"></iframe>'),
            "https://wwals.lanzouw.com/fn": FakeResp(text=fn_html),
            "https://apifile.woozooo.com/ajaxfile.php": FakeResp(
                json_data={"zt": 1, "dom": "https://cdn.x.com", "url": "?TOKEN"},
            ),
            "https://cdn.x.com/file/": FakeResp(
                text="BINARY", content_type="application/octet-stream", url="https://cdn.x.com/file/?TOKEN",
            ),
        })
        result = await lanzou.resolve(client, "https://wwals.lanzouw.com/abc", H)
        self.assertIsNotNone(result)
        self.assertTrue(result.ok)
        self.assertEqual(result.url, "https://cdn.x.com/file/?TOKEN")

    async def test_file_page_with_acw_challenge(self):
        fn_html = (
            "var ajaxdata = 'K2J2'; var wp_sign = 'VTNVawEwATAD';"
            "var domain1 = 'https://apifile.woozooo.com/ajaxfile.php?file=332995915';"
        )
        arg1 = "274E1264B626E35EEB058EECE01149F3496502CE"
        routes = {
            "https://wwals.lanzouw.com/abc": FakeResp(text='<iframe src="/fn?tok"></iframe>'),
            "https://wwals.lanzouw.com/fn": FakeResp(text=fn_html),
            "https://apifile.woozooo.com/ajaxfile.php": FakeResp(
                json_data={"zt": 1, "dom": "https://cdn.x.com", "url": "?TOKEN"},
            ),
        }
        state = {"n": 0, "cookies": []}

        class ChallengeClient(FakeClient):
            async def get(self, url, **kwargs):
                if url.startswith("https://cdn.x.com/file/"):
                    state["n"] += 1
                    state["cookies"].append(kwargs.get("headers", {}).get("Cookie", ""))
                    if state["n"] == 1:
                        return FakeResp(text=f"<script>var arg1='{arg1}';</script>")
                    return FakeResp(
                        text="BINARY", content_type="application/octet-stream",
                        url="https://cdn.x.com/file/?TOKEN",
                    )
                return await super().get(url, **kwargs)

        result = await lanzou.resolve(ChallengeClient(routes), "https://wwals.lanzouw.com/abc", H)
        self.assertIsNotNone(result)
        self.assertTrue(result.ok)
        self.assertEqual(result.url, "https://cdn.x.com/file/?TOKEN")
        # 挑战页后必须携带算出的 acw_sc__v2 cookie
        self.assertTrue(any("acw_sc__v2=" in c for c in state["cookies"]), state["cookies"])

    async def test_folder_takes_first_file(self):
        folder_html = (
            "<html>var ib0grn='1'; var _gystg='k'; "
            "data:{'lx':2,'fid':13987798,'uid':'5443007','puid':'PU',"
            "'t':ib0grn,'k':_gystg}</html>"
        )
        client = FakeClient({
            "https://wwals.lanzouw.com/b01gibioxi": FakeResp(text=folder_html),
            "https://wwals.lanzouw.com/filemoreajax": FakeResp(
                json_data={"zt": 1, "text": [{"id": "i0dIG4h889if", "name_all": "包.apk", "size": "67M"}]},
            ),
            "https://wwals.lanzouw.com/i0dIG4h889if": FakeResp(text='<iframe src="/fn?tok"></iframe>'),
            "https://wwals.lanzouw.com/fn": FakeResp(
                text="var ajaxdata='K'; var wp_sign='S'; var domain1='https://apifile.woozooo.com/ajaxfile.php?file=332995915';"
            ),
            "https://apifile.woozooo.com/ajaxfile.php": FakeResp(
                json_data={"zt": 1, "dom": "https://cdn.x.com", "url": "?TOKEN"},
            ),
            "https://cdn.x.com/file/": FakeResp(
                text="BINARY", content_type="application/octet-stream", url="https://cdn.x.com/file/?TOKEN",
            ),
        })
        result = await lanzou.resolve(client, "https://wwals.lanzouw.com/b01gibioxi", H)
        self.assertIsNotNone(result)
        self.assertTrue(result.ok)
        self.assertEqual(result.filename, "包.apk")

    async def test_human_verify_falls_back_to_browser(self):
        """走到人机关卡时，改走浏览器下载兜底（kind=browser，保留原始页面 URL）。"""
        fn_html = (
            "var ajaxdata='K'; var wp_sign='S'; "
            "var domain1='https://apifile.woozooo.com/ajaxfile.php?file=332995915';"
        )
        arg1 = "274E1264B626E35EEB058EECE01149F3496502CE"
        routes = {
            "https://wwals.lanzouw.com/abc": FakeResp(text='<iframe src="/fn?tok"></iframe>'),
            "https://wwals.lanzouw.com/fn": FakeResp(text=fn_html),
            "https://apifile.woozooo.com/ajaxfile.php": FakeResp(
                json_data={"zt": 1, "dom": "https://cdn.x.com", "url": "?TOKEN"},
            ),
            "https://cdn.x.com/file/ajax.php": FakeResp(
                json_data={"zt": 1, "dom": None, "url": "?SignError"},
            ),
        }
        state = {"n": 0}

        class ChallengeClient(FakeClient):
            async def get(self, url, **kwargs):
                if url.startswith("https://cdn.x.com/file/"):
                    state["n"] += 1
                    if state["n"] == 1:
                        return FakeResp(text=f"<script>var arg1='{arg1}';</script>")
                    return FakeResp(text="'file':'FTOK','sign':'STOK'")
                return await super().get(url, **kwargs)

        result = await lanzou.resolve(ChallengeClient(routes), "https://wwals.lanzouw.com/abc", H)
        self.assertIsNotNone(result)
        self.assertTrue(result.ok)
        self.assertEqual(result.kind, "browser")
        self.assertEqual(result.url, "https://wwals.lanzouw.com/abc")


if __name__ == "__main__":
    unittest.main(verbosity=2)
