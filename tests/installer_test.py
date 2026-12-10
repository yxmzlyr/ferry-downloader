"""安装器核心逻辑测试：全新安装、覆盖升级、校验失败。

用手上的 release payload（installer/ferry-app.zip）在临时目录里真解压，
不碰用户真实安装目录、不建快捷方式、不写注册表。
"""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "installer" / "setup_main.py"
PAYLOAD = ROOT / "installer" / "ferry-app.zip"


def _load():
    spec = importlib.util.spec_from_file_location("ferry_setup_main", SETUP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _NoopProgress:
    def __init__(self):
        self.last = ""

    def update(self, percent: int, text: str) -> None:
        self.last = f"{percent}|{text}"


@unittest.skipUnless(PAYLOAD.exists(), "缺少 installer/ferry-app.zip，先跑 build_installer.py")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.sm = _load()
        self.sm.log = lambda *_a, **_k: None        # 不写用户日志
        self.sm._shortcuts = lambda *_a, **_k: None  # 不建快捷方式
        self.sm._register = lambda *_a, **_k: None   # 不写注册表
        self._tmp = tempfile.TemporaryDirectory()
        self.target = Path(self._tmp.name) / "Programs" / "Ferry"
        self.sm.target_dir = lambda: self.target

    def tearDown(self):
        self._tmp.cleanup()

    def test_fresh_install_creates_required_files(self):
        ok, message = self.sm.install(_NoopProgress())
        self.assertTrue(ok, message)
        self.assertTrue((self.target / "Ferry.exe").is_file())
        self.assertTrue((self.target / "_internal" / "python313.dll").is_file())
        self.assertTrue((self.target / "uninstall.cmd").is_file())
        self.assertGreater((self.target / "version.txt").stat().st_size, 0)

    def test_upgrade_removes_stale_files(self):
        ok, message = self.sm.install(_NoopProgress())
        self.assertTrue(ok, message)
        stale = self.target / "_internal" / "stale-from-old-version.dll"
        stale.write_bytes(b"old")
        self.assertTrue(stale.exists())

        ok, message = self.sm.install(_NoopProgress())
        self.assertTrue(ok, message)
        # 全新解压 + 目录替换：旧版本残留文件不应留下
        self.assertFalse(stale.exists(), "覆盖安装后仍残留旧版本文件")

    def test_verify_rejects_missing_python_dll(self):
        staging = Path(self._tmp.name) / "check"
        (staging / "_internal").mkdir(parents=True)
        (staging / "Ferry.exe").write_bytes(b"x")
        problem = self.sm.verify(staging)
        self.assertIn("python313.dll", problem)

    def test_verify_rejects_missing_cryptography_rust(self):
        """原生扩展缺失必须拦住 —— 缺它后端会完全起不来。"""
        staging = Path(self._tmp.name) / "check3"
        (staging / "_internal" / "cryptography" / "hazmat" / "bindings").mkdir(parents=True)
        (staging / "Ferry.exe").write_bytes(b"x")
        (staging / "_internal" / "python313.dll").write_bytes(b"x")
        problem = self.sm.verify(staging)
        self.assertIn("_rust.pyd", problem)

    def test_verify_rejects_too_few_files(self):
        staging = Path(self._tmp.name) / "check2"
        (staging / "_internal" / "cryptography" / "hazmat" / "bindings").mkdir(parents=True)
        (staging / "Ferry.exe").write_bytes(b"x")
        (staging / "_internal" / "python313.dll").write_bytes(b"x")
        (staging / "_internal" / "cryptography" / "hazmat" / "bindings" / "_rust.pyd").write_bytes(b"x")
        problem = self.sm.verify(staging)
        self.assertIn("过少", problem)


if __name__ == "__main__":
    unittest.main(verbosity=2)
