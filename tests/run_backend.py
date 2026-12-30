"""运行后端离线回归。临时数据库、下载分片和缓存仅在本次进程内使用。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

SUITES = (
    "unit_test", "engine_test", "transfer_test", "rss_test",
    "quark_test", "updater_retry_test", "lanzou_test", "stability_test", "window_api_test",
)


def offline(event, args):
    # Windows 的 asyncio 使用本机回环连接唤醒事件循环。
    if event == "socket.getaddrinfo" or (
        event == "socket.connect" and args[1][0] not in ("127.0.0.1", "::1")
    ):
        raise OSError("Offline regression suite: external connections disabled")


def main() -> int:
    sys.addaudithook(offline)
    with tempfile.TemporaryDirectory(prefix="ferry-backend-") as tmp:
        tempfile.tempdir = tmp
        # 基础用例不依赖运行机器的代理或证书，异常配置由稳定性用例逐项注入。
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR"):
            os.environ.pop(name, None)
            os.environ.pop(name.lower(), None)
        os.environ.update(
            NO_PROXY="*",
            FERRY_DATA_DIR=str(Path(tmp) / "data"),
            FERRY_CACHE_ROOT=str(Path(tmp) / "cache"),
            FERRY_TEST_MODE="1",
            FERRY_TEST_ALLOW_LOCAL_URLS="1",  # 模拟更新源无需真实 DNS。
        )
        suite = unittest.defaultTestLoader.loadTestsFromNames(SUITES)
        # 视频提取用例是独立的 test_* 函数，unittest 默认不会收集。
        import extractor_test

        for name, fn in vars(extractor_test).items():
            if name.startswith("test_") and callable(fn):
                suite.addTest(unittest.FunctionTestCase(fn))
        result = unittest.TextTestRunner(verbosity=2 if "-v" in sys.argv else 1).run(suite)
        return int(not result.wasSuccessful())


if __name__ == "__main__":
    raise SystemExit(main())
