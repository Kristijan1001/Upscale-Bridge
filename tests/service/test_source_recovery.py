"""One local HTTP fixture for interrupted original-media transfers; no playback."""
import hashlib
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import time
from types import SimpleNamespace
import unittest
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from pc.service import BridgeHandler


class SourceRecoveryTests(unittest.TestCase):
    def test_short_response_resumes_exact_bytes_and_rejects_changed_source(self):
        payload = bytes(range(256)) * 2400
        hits = []
        stalled_resume = threading.Event()
        resumed_before_close = []

        class Origin(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_HEAD(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()

            def do_GET(self):
                requested = self.headers.get("Range")
                if requested == "bytes=0-1":
                    self.send_response(206)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", "2")
                    total = "*" if self.path == "/unknown" else len(payload)
                    self.send_header("Content-Range", f"bytes 0-1/{total}")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(payload[:2])
                    return
                prior = any(path == self.path for path, _, _ in hits)
                hits.append((self.path, requested, self.headers.get("If-Range")))
                if self.path == "/stall":
                    if prior:
                        stalled_resume.set()
                    # Headers may legitimately take longer than a body-read
                    # timeout when an online source is opened for the first time.
                    time.sleep(.2)
                start, end = 0, len(payload) - 1
                if requested:
                    left, right = requested[6:].split("-")
                    start, end = (int(left), min(int(right), end) if right else end) if left else (len(payload) - int(right), end)
                    if self.path == "/eof" and right and int(right) >= len(payload):
                        # Observed Jellyfin/TorBox response for a range past EOF.
                        self.send_response(206)
                        self.send_header("Content-Length", str(int(right) - start + 1))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.wfile.write(payload[start:])
                        return
                status = 206 if requested else 200
                if self.path == "/ignored":
                    status, start, end = 200, 0, len(payload) - 1
                if self.path == "/oversized":
                    end = len(payload) - 1
                if prior and self.path == "/prefix":
                    status, start, end = 200, 0, len(payload) - 1
                self.send_response(status)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(end - start + 1))
                self.send_header("ETag", '"changed"' if prior and self.path == "/validator" else '"fixture-v1"')
                self.send_header("Connection", "close")
                if status == 206:
                    total = "*" if self.path == "/unknown" else len(payload) + int(prior and self.path == "/size")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                self.end_headers()
                body = payload[start:end + 1]
                # Deliberately lie about the first response's body length.
                self.wfile.write(b"" if self.path == "/empty" else body if self.path == "/ignored" else body[:70013] if self.path == "/repeat" or not prior else body)
                self.wfile.flush()
                if self.path == "/stall" and not prior:
                    resumed_before_close.append(stalled_resume.wait(2))
                self.close_connection = True

        class Proxy(BridgeHandler):
            def _dispatch(self):
                generation = SimpleNamespace(source_urls=[self.server.origin + self.path], cancelled=threading.Event(),
                                             source_identities={}, source_identity_lock=threading.RLock())
                self._source(generation, 0)

        class QuietServer(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, *args):
                pass

        origin = QuietServer(("127.0.0.1", 0), Origin)
        proxy = QuietServer(("127.0.0.1", 0), Proxy)
        proxy.origin = f"http://127.0.0.1:{origin.server_port}"
        proxy.config = SimpleNamespace(upstream_timeout_seconds=3,
                                       upstream_read_timeout_seconds=.1, access_log=False)
        threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (origin, proxy)]
        for thread in threads:
            thread.start()
        opener = build_opener(ProxyHandler({}))
        try:
            for path, bounds in (("/full", None), ("/bounded", (101, 200100)), ("/stall", None), ("/repeat", None)):
                headers = {"Range": f"bytes={bounds[0]}-{bounds[1]}"} if bounds else {}
                with opener.open(Request(f"http://127.0.0.1:{proxy.server_port}" + path, headers=headers), timeout=4) as response:
                    actual = response.read()
                    expected = payload[bounds[0]:bounds[1] + 1] if bounds else payload
                    self.assertEqual(hashlib.sha256(actual).digest(), hashlib.sha256(expected).digest())
                    self.assertEqual(int(response.headers["Content-Length"]), len(expected))
                calls = [hit for hit in hits if hit[0] == path]
                offset, last = (bounds[0] + 70013, bounds[1]) if bounds else (70013, len(payload) - 1)
                self.assertEqual(calls[1][1:], (f"bytes={offset}-{last}", '"fixture-v1"'))
                if path == "/repeat":
                    self.assertGreater(len(calls), 6)
            self.assertEqual(resumed_before_close, [True])
            proxy.config.upstream_request_bytes = 100000
            with opener.open(f"http://127.0.0.1:{proxy.server_port}/segments", timeout=4) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), payload)
                self.assertEqual(int(response.headers["Content-Length"]), len(payload))
            calls = [hit for hit in hits if hit[0] == "/segments"]
            self.assertEqual(calls[0][1], "bytes=0-99999")
            self.assertGreater(len(calls), 6)
            self.assertTrue(all(int(hit[1].split("-")[1]) - int(hit[1].split("=")[1].split("-")[0]) < 100000 for hit in calls))
            for path in ("/unknown",):
                with self.assertRaises(HTTPError) as failure:
                    opener.open(f"http://127.0.0.1:{proxy.server_port}" + path, timeout=4)
                self.assertEqual(failure.exception.code, 502)
                failure.exception.close()
            with opener.open(f"http://127.0.0.1:{proxy.server_port}/oversized", timeout=4) as response:
                self.assertEqual(response.read(), payload)
            with opener.open(Request(f"http://127.0.0.1:{proxy.server_port}/oversized", headers={"Range": "bytes=614000-614087"}), timeout=4) as response:
                self.assertEqual(response.read(), payload[614000:614088])
                self.assertEqual(response.headers["Content-Length"], "88")
                self.assertEqual(response.headers["Content-Range"], "bytes 614000-614087/614400")
            with opener.open(Request(f"http://127.0.0.1:{proxy.server_port}/eof", headers={"Range": "bytes=600000-8988607"}), timeout=4) as response:
                self.assertEqual(response.read(), payload[600000:])
                self.assertEqual(response.headers["Content-Range"], "bytes 600000-614399/614400")
            self.assertTrue(all(int(hit[1].split("-")[1]) < len(payload) for hit in hits if hit[0] == "/eof"))
            with opener.open(f"http://127.0.0.1:{proxy.server_port}/ignored", timeout=4) as response:
                self.assertEqual(response.read(), payload)
            with opener.open(Request(f"http://127.0.0.1:{proxy.server_port}/suffix", headers={"Range": "bytes=-10000"}), timeout=4) as response:
                self.assertEqual(response.status, 206)
                self.assertEqual(response.read(), payload[-10000:])
            with opener.open(Request(f"http://127.0.0.1:{proxy.server_port}/head", method="HEAD"), timeout=4) as response:
                self.assertEqual(int(response.headers["Content-Length"]), len(payload))
                self.assertEqual(response.read(), b"")
            proxy.config.upstream_request_bytes = 8 * 1024**2
            for path in ("/prefix", "/size", "/validator"):
                with opener.open(f"http://127.0.0.1:{proxy.server_port}" + path, timeout=4) as response:
                    with self.assertRaises(IncompleteRead) as failure:
                        response.read()
                    self.assertEqual(failure.exception.partial, payload[:70013])
            with self.assertRaises(HTTPError) as failure:
                opener.open(f"http://127.0.0.1:{proxy.server_port}/empty", timeout=10)
            self.assertEqual(failure.exception.code, 502)
            failure.exception.close()
            self.assertEqual(len([hit for hit in hits if hit[0] == "/empty"]), 6)
        finally:
            for server in (proxy, origin):
                server.shutdown()
                server.server_close()
            for thread in threads:
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
