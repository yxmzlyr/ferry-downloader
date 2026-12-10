"""复现更新检查在异常上游下的表现：502 / HTML 200 / 超时。"""
import asyncio
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ["FERRY_DATA_DIR"] = r"D:\多程下载器\tests\_probe_data"
os.environ["FERRY_TEST_MODE"] = "1"

import sys

sys.path.insert(0, r"D:\多程下载器\server")
sys.path.insert(0, r"D:\多程下载器")

import httpx  # noqa: E402

from app.core import updater  # noqa: E402

HTML_502 = b"<html><body><h1>502 Bad Gateway</h1><hr>nginx</body></html>"
HTML_OK = b"<html><body>login required</body></html>"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/502"):
            self.send_response(502)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(HTML_502)))
            self.end_headers()
            self.wfile.write(HTML_502)
        elif self.path.startswith("/html200"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(HTML_OK)))
            self.end_headers()
            self.wfile.write(HTML_OK)
        elif self.path.startswith("/slow"):
            time.sleep(20)
            self.send_response(200)
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()


def serve(port):
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


async def probe(base):
    cases = ["/502/manifest.json", "/html200/manifest.json", "/slow/manifest.json"]
    async with httpx.AsyncClient() as client:
        for path in cases:
            started = time.time()
            state = await updater.check(base + path, client)
            cost = time.time() - started
            print(f"{path:26s} -> stage={state['stage']:10s} {cost:5.1f}s error={state['error']!r}")


port = 18731
threading.Thread(target=serve, args=(port,), daemon=True).start()
time.sleep(0.5)
asyncio.run(probe(f"http://127.0.0.1:{port}"))
