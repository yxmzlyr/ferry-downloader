"""本地测试源：支持 Range / 无 Range / 限速 / 故障注入 / HLS / RSS 的 HTTP 服务。"""
from __future__ import annotations

import hashlib
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PORT = int(os.environ.get("FIXTURE_PORT", "8901"))
BLOCK = bytes((i * 37 + 11) % 256 for i in range(65536))
_counter_lock = threading.Lock()
_flaky_hits: dict[str, int] = {}


def payload(size: int) -> bytes:
    if size <= 0:
        return b""
    repeat = size // len(BLOCK) + 1
    return (BLOCK * repeat)[:size]


def aes_key() -> bytes:
    return bytes(range(16))


def aes_encrypt(data: bytes, iv: int) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives import padding

    padder = padding.PKCS7(128).padder()
    padded = padder.update(data) + padder.finalize()
    enc = Cipher(algorithms.AES(aes_key()), modes.CBC(iv.to_bytes(16, "big"))).encryptor()
    return enc.update(padded) + enc.finalize()


def hls_playlist(n: int, encrypted: bool) -> str:
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:4", "#EXT-X-MEDIA-SEQUENCE:7"]
    if encrypted:
        lines.append('#EXT-X-KEY:METHOD=AES-128,URI="key.bin"')
    for i in range(n):
        lines.append("#EXTINF:4.0,")
        lines.append(f"seg{i}.ts?enc={1 if encrypted else 0}")
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


def feed_xml(base: str) -> str:
    items = []
    for i, name in enumerate(("alpha.bin", "beta.bin")):
        items.append(
            f"<item><title>Ferry Test {name}</title>"
            f"<link>{base}/file/{name}?size=65536</link>"
            f"<guid>fixture-{i}</guid><pubDate>Sun, 15 Nov 2026 12:00:0{i} GMT</pubDate></item>"
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>'
        "<title>Ferry Fixture</title>" + "".join(items) + "</channel></rss>"
    )


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # 安静
        pass

    def do_HEAD(self):
        self._serve(head_only=True)

    def do_GET(self):
        self._serve(head_only=False)

    def _serve(self, head_only: bool):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        try:
            if path == "/health":
                self._body(b"ok")
            elif path == "/feed.xml":
                base = f"http://127.0.0.1:{PORT}"
                self._body(feed_xml(base).encode("utf-8"), "application/rss+xml; charset=utf-8")
            elif path == "/feed_big.xml":
                base = f"http://127.0.0.1:{PORT}"
                items = "".join(
                    f"<item><title>Big {i}</title><link>{base}/file/big{i}.bin?size=1024</link>"
                    f"<guid>big-{i}</guid></item>"
                    for i in range(350)
                )
                xml = (
                    '<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>'
                    "<title>Big</title>" + items + "</channel></rss>"
                )
                self._body(xml.encode("utf-8"), "application/rss+xml; charset=utf-8")
            elif path.startswith("/hls/"):
                self._hls(path, head_only)
            elif path.startswith("/flaky/"):
                # 只让「续传请求」（Range 起点 > 0）失败，探测与首片不受影响
                key = path
                range_header = self.headers.get("Range") or ""
                matched = re.match(r"bytes=(\d+)-", range_header)
                start = int(matched.group(1)) if matched else 0
                with _counter_lock:
                    hit = _flaky_hits.get(key, 0) + 1
                    _flaky_hits[key] = hit
                if start > 0 and hit <= int(query.get("fail", ["2"])[0]):
                    self._body(b"temporary failure", status=500)
                    return
                self._file(path, query, head_only, ranged=True)
            elif path.startswith("/norange/"):
                self._file(path, query, head_only, ranged=False)
            elif path.startswith("/slow/"):
                self._slow(path, query, head_only)
            elif path.startswith("/file/"):
                self._file(path, query, head_only, ranged=True)
            else:
                self._body(b"not found", status=404)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _body(self, data: bytes, content_type: str = "application/octet-stream", status: int = 200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _file(self, path: str, query, head_only: bool, *, ranged: bool):
        name = path.rsplit("/", 1)[-1]
        size = int(query.get("size", ["4194304"])[0])
        data = payload(size)
        etag = f'"{hashlib.sha256(data).hexdigest()[:16]}"'
        range_header = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if ranged and range_header:
            matched = re.match(r"bytes=(\d+)-(\d*)", range_header.strip())
            if matched:
                start = int(matched.group(1))
                end = int(matched.group(2)) if matched.group(2) else size - 1
                end = min(end, size - 1)
                if start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
        chunk = data[start:end + 1]
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(chunk)))
        self.send_header("Accept-Ranges", "bytes" if ranged else "none")
        self.send_header("ETag", etag)
        self.send_header("Last-Modified", "Sun, 15 Nov 2026 12:00:00 GMT")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if query.get("disposition", ["0"])[0] == "1":
            self.send_header(
                "Content-Disposition",
                "attachment; filename=\"fallback.bin\"; "
                "filename*=UTF-8''%E6%8A%A5%E5%91%8A%202026.bin",
            )
        self.end_headers()
        if not head_only:
            self.wfile.write(chunk)

    def _slow(self, path: str, query, head_only: bool):
        size = int(query.get("size", ["8388608"])[0])
        rate = int(query.get("rate", ["524288"])[0])  # B/s
        data = payload(size)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header("Accept-Ranges", "none")
        self.end_headers()
        if head_only:
            return
        step = max(rate // 10, 4096) if rate > 0 else 65536
        for offset in range(0, size, step):
            self.wfile.write(data[offset:offset + step])
            self.wfile.flush()
            if rate > 0:
                time.sleep(step / rate)

    def _hls(self, path: str, head_only: bool):
        name = path.rsplit("/", 1)[-1]
        query = parse_qs(urlparse(self.path).query)
        n = int(query.get("n", ["4"])[0])
        encrypted = query.get("enc", ["0"])[0] == "1"
        if name == "playlist.m3u8":
            body = hls_playlist(n, encrypted).encode()
            self._body(body, "application/vnd.apple.mpegurl")
            return
        if name == "key.bin":
            self._body(aes_key())
            return
        matched = re.match(r"seg(\d+)\.ts", name)
        if matched:
            index = int(matched.group(1))
            raw = payload(100000 + index)
            if encrypted:
                raw = aes_encrypt(raw, 7 + index)
            self._body(raw)
            return
        self._body(b"not found", status=404)


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    """客户端主动断开是测试常态（暂停/取消），不要刷 traceback。"""

    daemon_threads = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def main() -> None:
    server = QuietThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"fixture listening on {PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
