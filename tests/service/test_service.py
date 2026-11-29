"""Security and HTTP lifecycle tests with a lightweight fake media worker.

These tests never load ONNX, mpv, VapourSynth or a real Jellyfin account.
"""

import contextlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from pc.config import BridgeConfig
from pc.service import ApiError, BridgeHandler, BridgeHTTPServer, PairingAuthority, SourcePolicy, create_server


MEDIA = b"original-media-fixture-0123456789"
OUTPUT = b"\x1aE\xdf\xa3fake-worker-generation-payload"
SUBTITLES = b"\x1aE\xdf\xa3fake-subtitle-bundle"
PROFILES = [{"id": "general", "name": "General", "description": "Fake only", "videoFormat": "hevc"},
            {"id": "rgb", "name": "RGB", "description": "Fake only", "videoFormat": "ffv1"}]


class FakeWorker:
    instances = []

    def __init__(self, config, profile, source_url, output_path, start_seconds=0,
                 audio_stream_index=None, subtitle_stream_index=None, subtitle_urls=None, on_update=None):
        self.source_url, self.output_path, self.start_seconds = source_url, Path(output_path), start_seconds
        self.stopped = threading.Event()
        self.data = {"state": "starting", "durationSeconds": 30.0, "width": 1280, "height": 720,
                     "videoFormat": profile["videoFormat"], "processedSeconds": 24.0, "pauseSupported": False,
                     "subtitleBundleExpected": bool(subtitle_urls), "subtitleBundleReady": False}
        self.__class__.instances.append(self)

    @property
    def status(self):
        return dict(self.data)

    def start(self):
        self.thread = threading.Thread(target=self._write, daemon=True)
        self.thread.start()

    def _write(self):
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.data["state"] = "running"
        with self.output_path.open("wb") as output:
            for chunk in (OUTPUT[:8], OUTPUT[8:20], OUTPUT[20:]):
                if self.stopped.wait(0.04):
                    self.data["state"] = "stopped"
                    return
                output.write(chunk)
                output.flush()
        if self.data["subtitleBundleExpected"]:
            self.output_path.with_name("subtitles.mkv").write_bytes(SUBTITLES)
            self.data["subtitleBundleReady"] = True
        self.data.update(state="complete", bytesReady=len(OUTPUT))

    def pause(self, paused):
        self.data["pauseRequested"] = paused

    def set_flow_control(self, position_seconds, paused):
        self.flow = (position_seconds, paused)

    def stop(self):
        self.stopped.set()
        if hasattr(self, "thread"):
            self.thread.join(timeout=2)


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _respond(self):
        self.server.hits.append(self.path)
        if "/redirect/" in self.path:
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/private-metadata")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = b"#EXTM3U\nhttp://169.254.169.254/private-metadata\n" if "/manifest/" in self.path else MEDIA
        status = 200
        range_value = self.headers.get("Range")
        total = len(body)
        if range_value:
            start, end = range_value.removeprefix("bytes=").split("-")
            start, end = int(start), int(end) if end else len(body) - 1
            body, status = body[start:end + 1], 206
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        if getattr(self.server, "media_etag", None):
            self.send_header("ETag", self.server.media_etag)
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = _respond
    do_HEAD = _respond


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = SourcePolicy(BridgeConfig(allowed_jellyfin_origins=["http://127.0.0.1:8096", "http://192.168.0.10:8096"]))

    def test_exact_server_and_port_only(self):
        bad = ["http://127.0.0.1:80/Videos/id/stream", "http://127.0.0.1.evil:8096/Videos/id/stream",
               "file:///Videos/id/stream", "http://user:pass@127.0.0.1:8096/Videos/id/stream",
               "http://169.254.169.254/Videos/id/stream", "http://127.0.0.1:8096/System/Configuration",
               "http://127.0.0.1:8096/Videos/%2e%2e/System/Configuration",
               "http://127.0.0.1:8096/Videos/%252e%252e/System/Configuration"]
        for url in bad:
            with self.subTest(url=url), self.assertRaises(ApiError):
                self.policy.normalize(url)

    def test_jellyfin_hls_becomes_original_with_selected_media_source(self):
        source = self.policy.normalize("http://192.168.0.10:8096/Videos/id/master.m3u8?api_key=secret&MediaSourceId=chosen&VideoCodec=h264&StartTimeTicks=999")
        self.assertEqual(source, "http://127.0.0.1:8096/Videos/id/stream?api_key=secret&MediaSourceId=chosen&static=true")

    def test_subtitle_path_remains_on_pinned_origin(self):
        source = self.policy.normalize("http://192.168.0.10:8096/Videos/id/source/Subtitles/1/Stream.ass?api_key=secret", subtitle=True)
        self.assertEqual(urlsplit(source).netloc, "127.0.0.1:8096")
        self.assertIn("Subtitles/1/Stream.ass", source)


class PairingTests(unittest.TestCase):
    def test_persistent_hashes_single_use_codes_and_rate_limit(self):
        with tempfile.TemporaryDirectory() as temporary:
            now = [100.0]
            config = BridgeConfig(private_dir=temporary, work_dir=str(Path(temporary) / "work"), pairing_attempts_per_minute=2)
            authority = PairingAuthority(config, clock=lambda: now[0], protect=False)
            original_code = authority.current_code()
            token = authority.pair(original_code, "Tablet", "127.0.0.1")
            self.assertNotEqual(original_code, authority.current_code())
            self.assertNotIn(token, authority.path.read_text())
            self.assertIn(hashlib.sha256(token.encode()).hexdigest(), authority.path.read_text())
            loaded = PairingAuthority(config, clock=lambda: now[0], protect=False)
            self.assertEqual(authority.authenticate("Bearer " + token), loaded.authenticate("Bearer " + token))
            with self.assertRaises(ApiError) as invalid:
                authority.pair("nope", "Bad", "127.0.0.1")
            self.assertEqual(invalid.exception.status, 401)
            with self.assertRaises(ApiError) as limited:
                authority.pair(authority.current_code(), "Blocked", "127.0.0.1")
            self.assertEqual(limited.exception.status, 429)
            now[0] += 61
            self.assertTrue(authority.pair(authority.current_code(), "Allowed", "127.0.0.1"))


class StreamWriteTests(unittest.TestCase):
    def test_partial_send_then_timeout_does_not_duplicate_bytes(self):
        class BackpressuredSocket:
            def __init__(self):
                self.output = bytearray()
                self.calls = 0

            def send(self, pending):
                self.calls += 1
                if self.calls == 2:
                    raise socket.timeout()
                sent = min(3, len(pending))
                self.output.extend(pending[:sent])
                return sent

        handler = BridgeHandler.__new__(BridgeHandler)
        handler.connection = BackpressuredSocket()
        generation = SimpleNamespace(cancelled=threading.Event())
        handler._write_media(b"B\r\nhello world\r\n", generation)
        self.assertEqual(handler.connection.output, b"B\r\nhello world\r\n")
        generation.cancelled.set()
        with self.assertRaises(ConnectionAbortedError):
            handler._write_media(b"must not be sent", generation)


class ListenerBindingTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows exclusive listener behavior")
    def test_wildcard_listener_rejects_legacy_reuseaddr_on_all_addresses(self):
        config = BridgeConfig(listen_host="0.0.0.0", port=0)
        manager = SimpleNamespace(port=0, close=lambda: None)
        with BridgeHTTPServer(config, manager, None) as server:
            # Match the production wildcard listener. An older bridge using
            # SO_REUSEADDR cannot bind either the wildcard or a specific IP.
            for host in ("0.0.0.0", "127.0.0.1"):
                with self.subTest(host=host), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as legacy:
                    legacy.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    with self.assertRaises(OSError):
                        legacy.bind((host, server.server_port))
                        legacy.listen()


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.fixture = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        self.fixture.hits = []
        self.fixture_thread = threading.Thread(target=self.fixture.serve_forever, daemon=True)
        self.fixture_thread.start()
        fixture_base = f"http://127.0.0.1:{self.fixture.server_port}"
        config = BridgeConfig(listen_host="127.0.0.1", port=0, public_base_url="",
                              jellyfin_base_url=fixture_base, allowed_jellyfin_origins=[fixture_base],
                              private_dir=str(Path(self.temporary.name) / "private"),
                              work_dir=str(Path(self.temporary.name) / "sessions"), startup_wait_seconds=0.1,
                              stream_wait_seconds=3, min_free_disk_bytes=0, access_log=True)
        authority = PairingAuthority(config, protect=False)
        self.server = create_server(config, FakeWorker, lambda _: list(PROFILES), authority)
        self.server.manager.public_base = lambda: f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = self.server.manager.public_base()
        self.source = fixture_base + "/Videos/test/stream?api_key=DO_NOT_LOG_THIS_JELLYFIN_SECRET"
        self.opener = build_opener(ProxyHandler({}))
        self.token = self.pair("Tablet")

    def test_local_lsfg_library_is_private_fixed_and_hash_verified(self):
        library = Path(self.temporary.name) / "owned-Lossless.dll"
        payload = b"MZ" + bytes(range(256)) * 4
        library.write_bytes(payload)
        with patch("pc.service.OWNED_LSFG_LIBRARY", library):
            with self.assertRaises(HTTPError) as unauthenticated:
                self.opener.open(self.base + "/api/lsfg/library")
            self.assertEqual(unauthenticated.exception.code, 401)
            unauthenticated.exception.close()
            headers = {"Authorization": "Bearer " + self.token}
            with self.opener.open(Request(self.base + "/api/lsfg/library", headers=headers, method="HEAD")) as response:
                self.assertEqual(response.read(), b"")
                self.assertEqual(response.headers["X-Content-SHA256"], hashlib.sha256(payload).hexdigest())
                self.assertEqual(int(response.headers["Content-Length"]), len(payload))
            with self.opener.open(Request(self.base + "/api/lsfg/library", headers=headers)) as response:
                self.assertEqual(response.read(), payload)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
            with self.assertRaises(HTTPError) as arbitrary_path:
                self.opener.open(Request(self.base + "/api/lsfg/library?path=anything", headers=headers))
            self.assertEqual(arbitrary_path.exception.code, 400)
            arbitrary_path.exception.close()
            library.unlink()
            with self.assertRaises(HTTPError) as missing:
                self.opener.open(Request(self.base + "/api/lsfg/library", headers=headers))
            self.assertEqual(missing.exception.code, 404)
            missing.exception.close()

    def fake_desktop(self, path, calls):
        player = {"pid": 7, "ipc": r"\\.\pipe\fake-desktop", "path": str(path), "title": "Desktop episode",
                  "positionSeconds": 61.0, "durationSeconds": 1400.0, "paused": False,
                  "audioStreamIndex": 1, "subtitleStreamIndex": 3, "registered": 1.0}
        self.server.manager.desktop = SimpleNamespace(
            current=lambda: dict(player) if calls is not None else None,
            pause_and_read=lambda found: calls.append(("pause", found["pid"])) or 62.5,
            return_to=lambda found, where, seconds, index=None: calls.append(("return", found["pid"], where, seconds)) or True)
        return player

    def test_desktop_handoff_streams_the_engine_chosen_file_and_returns_position(self):
        media = Path(self.temporary.name) / "desktop video.mkv"
        media.write_bytes(MEDIA)
        calls = []
        self.fake_desktop(media, calls)
        self.assertEqual(self.request("/api/desktop/playback")[0], 401)
        status, playing, _ = self.request("/api/desktop/playback", token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual((playing["available"], playing["supported"], playing["title"], playing["positionSeconds"]),
                         (True, True, "Desktop episode", 61.0))
        self.assertNotIn("desktop video", json.dumps(playing))  # no path or pipe reaches the tablet
        self.assertNotIn("pipe", json.dumps(playing))
        status, _, _ = self.request("/api/sessions", "POST", {"desktopHandoff": True, "sourceUrl": self.source, "profileId": "general"}, self.token)
        self.assertEqual(status, 400)
        self.assertEqual(calls, [])  # a rejected request never pauses the PC
        status, session, _ = self.request("/api/sessions", "POST", {"desktopHandoff": True, "profileId": "general", "startSeconds": 0}, self.token)
        self.assertEqual(status, 200, session)
        self.assertEqual(calls, [("pause", 7)])
        self.assertEqual((session["startSeconds"], session["title"]), (62.5, "Desktop episode"))
        self.assertNotIn("desktop video", json.dumps(session))
        state = self.server.manager.sessions[session["id"]]
        self.assertEqual((state.audio_index, state.subtitle_index), (1, 3))  # the PC's selected tracks
        worker = FakeWorker.instances[-1]
        self.assertEqual(self.request(worker.source_url)[1], MEDIA)
        status, part, headers = self.request(worker.source_url, headers={"Range": "bytes=3-9"})
        self.assertEqual((status, part, headers["Content-Range"]), (206, MEDIA[3:10], f"bytes 3-9/{len(MEDIA)}"))
        self.assertEqual(self.request(worker.source_url, headers={"Range": "bytes=-4"})[1], MEDIA[-4:])
        self.assertEqual(self.request(worker.source_url, headers={"Range": f"bytes={len(MEDIA)}-"})[0], 416)
        # Seeks and track/preset changes re-create from the opaque reference,
        # at the tablet's position, without touching the desktop player again.
        status, replaced, _ = self.request("/api/sessions", "POST", {"desktopSource": session["desktopSource"], "profileId": "general", "startSeconds": 100}, self.token)
        self.assertEqual(status, 200, replaced)
        self.assertEqual((replaced["startSeconds"], replaced["desktopSource"], calls), (100, session["desktopSource"], [("pause", 7)]))
        self.assertEqual(self.request("/api/sessions", "POST", {"desktopSource": "0" * 32, "profileId": "general"}, self.token)[0], 404)
        other = self.pair("Phone")
        self.assertEqual(self.request("/api/sessions", "POST", {"desktopSource": session["desktopSource"], "profileId": "general"}, other)[0], 404)
        self.assertEqual(self.request(f"/api/sessions/{replaced['id']}/progress", "POST",
                                      {"positionSeconds": 200.25, "paused": True, "generation": replaced["generation"]}, self.token)[0], 200)
        self.assertEqual(self.request(f"/api/sessions/{replaced['id']}", "DELETE", token=self.token)[0], 200)
        self.assertEqual(calls[-1], ("return", 7, str(media), 200.25))

    def test_other_video_links_are_fetched_but_never_pc_local_addresses(self):
        status, session, _ = self.request("/api/sessions", "POST", {"sourceUrl": "https://cdn.example.invalid/v.mkv?t=1", "profileId": "general"}, self.token)
        self.assertEqual(status, 200, session)
        self.assertEqual(self.server.manager.sessions[session["id"]].source_urls[0], "desktop-url:https://cdn.example.invalid/v.mkv?t=1")
        for bad in ("http://localhost:9000/admin", "http://127.0.0.5/x.mkv", "http://169.254.169.254/latest", "http://[::1]/x.mkv",
                    "ftp://example.invalid/x.mkv", "https://live.example.invalid/x.m3u8"):
            with self.subTest(bad=bad):
                self.assertIn(self.request("/api/sessions", "POST", {"sourceUrl": bad, "profileId": "general"}, self.token)[0], (400, 422))

    def test_tablet_source_must_be_served_by_the_requesting_tablet(self):
        port = self.fixture.server_port
        url = f"http://127.0.0.1:{port}/{'a' * 24}/media"
        status, session, _ = self.request("/api/sessions", "POST", {"tabletSource": url, "profileId": "general", "title": "Holiday"}, self.token)
        self.assertEqual(status, 200, session)
        self.assertEqual(session["title"], "Holiday")
        self.assertEqual(self.request(FakeWorker.instances[-1].source_url)[1], MEDIA)
        for bad in (f"http://127.0.0.2:{port}/{'a' * 24}/media",      # another device
                    f"http://127.0.0.1:{port}/short/media",            # not a token path
                    f"https://127.0.0.1:{port}/{'a' * 24}/media",
                    url + "?next=http://169.254.169.254/",
                    f"http://localhost:{port}/{'a' * 24}/media"):      # names, not the device IP
            with self.subTest(bad=bad):
                self.assertEqual(self.request("/api/sessions", "POST", {"tabletSource": bad, "profileId": "general"}, self.token)[0], 400)
        self.assertEqual(self.request("/api/sessions", "POST", {"tabletSource": url, "sourceUrl": self.source, "profileId": "general"}, self.token)[0], 400)

    def test_idle_live_stream_sends_matroska_void_keepalive(self):
        # Paused tablet, full render reserve: no new media for a while. The
        # stream must keep sending skippable filler instead of going silent.
        def first_chunk_then_idle(worker):
            worker.output_path.parent.mkdir(parents=True, exist_ok=True)
            worker.data["state"] = "running"
            with worker.output_path.open("wb") as output:
                output.write(OUTPUT[:12])
                output.flush()
                worker.stopped.wait(10)

        with patch.object(FakeWorker, "_write", first_chunk_then_idle), patch("pc.service.STREAM_KEEPALIVE_SECONDS", 0.3):
            session = self.create()
            started = time.monotonic()
            with self.opener.open(session["streamUrl"], timeout=10) as stream:
                received = stream.read(12 + 3 * 2)
            self.assertEqual(received, OUTPUT[:12] + b"\xec\x81\x00" * 2)
            self.assertLess(time.monotonic() - started, 5)
            self.request(f"/api/sessions/{session['id']}", "DELETE", token=self.token)

    def test_desktop_rehandoff_after_engine_restart_resumes_tablet_position(self):
        media = Path(self.temporary.name) / "desktop video.mkv"
        media.write_bytes(MEDIA)
        calls = []
        self.fake_desktop(media, calls)
        body = {"desktopHandoff": True, "profileId": "general", "resumeSeconds": 900.5, "expectTitle": "Desktop episode"}
        status, session, _ = self.request("/api/sessions", "POST", body, self.token)
        self.assertEqual((status, session.get("startSeconds")), (200, 900.5), session)
        status, refused, _ = self.request("/api/sessions", "POST", dict(body, expectTitle="Another show"), self.token)
        self.assertEqual((status, refused.get("error")), (409, "desktop_changed"))
        unknown = self.request("/api/sessions", "POST", {"desktopSource": "0" * 32, "profileId": "general"}, self.token)
        self.assertEqual((unknown[0], unknown[1].get("error")), (404, "desktop_source_not_found"))

    def test_desktop_handoff_streams_online_media_through_the_proxy(self):
        # A desktop stream (TorBox CDN, debrid, torrent server...) uses the
        # loopback proxy; redirects are followed like MPV follows them.
        calls = []
        self.fake_desktop(f"http://127.0.0.1:{self.fixture.server_port}/redirect/cdn.mkv?token=secret", calls)
        status, playing, _ = self.request("/api/desktop/playback", token=self.token)
        self.assertEqual((status, playing["available"], playing["supported"]), (200, True, True))
        self.assertNotIn("secret", json.dumps(playing))
        status, session, _ = self.request("/api/sessions", "POST", {"desktopHandoff": True, "profileId": "general"}, self.token)
        self.assertEqual(status, 200, session)
        self.assertNotIn("secret", json.dumps(session))
        self.assertEqual(calls, [("pause", 7)])

    def test_desktop_handoff_refuses_live_streams_and_idle_players(self):
        calls = []
        self.fake_desktop("https://live.example.invalid/channel/index.m3u8?token=secret", calls)
        status, playing, _ = self.request("/api/desktop/playback", token=self.token)
        self.assertEqual((status, playing["available"], playing["supported"]), (200, True, False))
        self.assertNotIn("secret", json.dumps(playing))
        self.assertEqual(self.request("/api/sessions", "POST", {"desktopHandoff": True, "profileId": "general"}, self.token)[0], 422)
        self.assertEqual(calls, [])
        self.fake_desktop(Path(self.temporary.name) / "missing.mkv", calls)
        self.assertEqual(self.request("/api/sessions", "POST", {"desktopHandoff": True, "profileId": "general"}, self.token)[0], 422)
        self.fake_desktop("unused", None)
        self.assertEqual(self.request("/api/desktop/playback", token=self.token)[1], {"available": False})
        self.assertEqual(self.request("/api/sessions", "POST", {"desktopHandoff": True, "profileId": "general"}, self.token)[0], 404)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.fixture.shutdown()
        self.fixture.server_close()
        self.fixture_thread.join(timeout=2)
        self.temporary.cleanup()

    def request(self, path, method="GET", body=None, token=None, headers=None):
        request_headers = dict(headers or {})
        if token:
            request_headers["Authorization"] = "Bearer " + token
        data = json.dumps(body).encode() if body is not None else None
        if data:
            request_headers["Content-Type"] = "application/json"
        request = Request(path if path.startswith("http") else self.base + path, data=data, method=method, headers=request_headers)
        try:
            response = self.opener.open(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            payload = response.read()
            value = json.loads(payload) if "application/json" in response.headers.get("Content-Type", "") else payload
            return response.status, value, response.headers

    def pair(self, name):
        status, body, _ = self.request("/api/pair", "POST", {"code": self.server.pairing.current_code(), "deviceName": name})
        self.assertEqual(status, 200)
        return body["token"]

    def create(self, **values):
        body = {"sourceUrl": self.source, "profileId": "general", "startSeconds": 0, "subtitleUrls": []}
        body.update(values)
        status, response, _ = self.request("/api/sessions", "POST", body, self.token)
        self.assertEqual(status, 200, response)
        return response

    def test_authentication_and_health(self):
        self.assertEqual(self.request("/api/health")[0], 200)
        self.assertEqual(self.request("/api/profiles")[0], 401)
        self.assertEqual(self.request("/api/profiles", token="x" * 43)[0], 401)
        self.assertEqual(self.request("/api/profiles", token=self.token)[1]["profiles"][0]["id"], "general")

    def test_second_bridge_cannot_share_a_running_listener(self):
        duplicate = None
        config = replace(self.server.config, port=self.server.server_port)
        try:
            with self.assertRaises(OSError):
                duplicate = create_server(config, FakeWorker, lambda _: list(PROFILES), self.server.pairing)
        finally:
            if duplicate is not None:
                duplicate.server_close()
        if os.name == "nt":
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as legacy:
                legacy.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                with self.assertRaises(OSError):
                    legacy.bind(("127.0.0.1", self.server.server_port))
                    legacy.listen()
        self.assertEqual(self.request("/api/health")[0], 200)
        self.assertEqual(self.request("/api/profiles", token=self.token)[1]["profiles"], PROFILES)

    def test_failed_duplicate_does_not_replace_the_running_pairing_code(self):
        code = self.server.pairing.current_code()
        code_path = self.server.pairing.directory / "pairing-code.txt"
        original_file = code_path.read_bytes()
        config = replace(self.server.config, port=self.server.server_port)
        # Guarantee that an incorrectly constructed second authority would
        # produce a different code, making this regression deterministic.
        with patch("pc.service.secrets.randbelow", return_value=(int(code) + 1) % 1_000_000):
            with self.assertRaises(OSError):
                create_server(config, FakeWorker, lambda _: list(PROFILES))
        self.assertEqual(code_path.read_bytes(), original_file)
        self.assertEqual(self.server.pairing.current_code(), code)
        self.assertEqual(self.request("/api/profiles", token=self.token)[0], 200)

    def test_growing_stream_then_completed_range(self):
        response = self.create()
        status, media, headers = self.request(response["streamUrl"])
        self.assertEqual((status, media), (200, OUTPUT))
        self.assertEqual(headers["Transfer-Encoding"], "chunked")
        status, media, headers = self.request(response["streamUrl"], headers={"Range": "bytes=4-7"})
        self.assertEqual((status, media), (206, OUTPUT[4:8]))
        self.assertEqual(headers["Content-Range"], f"bytes 4-7/{len(OUTPUT)}")

    def test_seek_revokes_old_generation_and_preserves_source_offset(self):
        initial = self.create(startSeconds=3)
        status, fresh, _ = self.request(f"/api/sessions/{initial['id']}/seek", "POST", {"seconds": 12}, self.token)
        self.assertEqual(status, 200)
        self.assertEqual(fresh["startSeconds"], 12)
        self.assertEqual(fresh["streamTimestampOriginSeconds"], 0)
        self.assertNotEqual(fresh["streamUrl"], initial["streamUrl"])
        self.assertEqual(self.request(initial["streamUrl"])[0], 404)
        self.assertEqual(self.request(fresh["streamUrl"])[1], OUTPUT)

    def test_owner_isolation_single_active_and_profile_replacement(self):
        initial = self.create()
        another = self.pair("Other tablet")
        self.assertEqual(self.request(f"/api/sessions/{initial['id']}", token=another)[0], 404)
        self.assertEqual(self.request("/api/sessions", "POST", {"sourceUrl": self.source}, another)[0], 409)
        replacement = self.create(profileId="rgb", startSeconds=8)
        self.assertEqual(replacement["videoFormat"], "ffv1")
        self.assertEqual(self.request(initial["streamUrl"])[0], 404)
        self.assertEqual(len(self.server.manager.sessions), 1)
        self.assertEqual(self.request(f"/api/sessions/{replacement['id']}", "DELETE", token=self.token)[0], 200)
        self.assertEqual(len(self.server.manager.sessions), 0)

    def test_worker_progress_is_not_playback_position(self):
        initial = self.create()
        self.assertIsNone(initial["playbackPositionSeconds"])
        status, response, _ = self.request(f"/api/sessions/{initial['id']}/progress", "POST", {"positionSeconds": 7, "paused": True}, self.token)
        self.assertEqual(status, 200)
        self.assertEqual(response["playbackPositionSeconds"], 7)
        self.assertEqual(response["processing"]["processedSeconds"], 24)
        self.assertEqual(FakeWorker.instances[-1].flow, (7, True))
        response = self.request(f"/api/sessions/{initial['id']}/pause", "POST", {"paused": True}, self.token)[1]
        self.assertTrue(response["playbackPaused"])
        self.assertFalse(response["processingPaused"])

    def test_retired_generation_cannot_pause_or_reposition_new_stream(self):
        initial = self.create(startSeconds=3)
        endpoint = f"/api/sessions/{initial['id']}"
        status, fresh, _ = self.request(endpoint + "/seek", "POST",
                                        {"seconds": 12, "generation": initial["generation"]}, self.token)
        self.assertEqual(status, 200)
        for action, body in (("pause", {"paused": True}),
                             ("progress", {"positionSeconds": 4, "paused": True}),
                             ("seek", {"seconds": 5})):
            with self.subTest(action=action):
                status, error, _ = self.request(endpoint + "/" + action, "POST",
                                                dict(body, generation=initial["generation"]), self.token)
                self.assertEqual((status, error["error"]), (409, "stale_generation"))
        current = self.request(endpoint, token=self.token)[1]
        self.assertEqual(current["generation"], fresh["generation"])
        self.assertEqual(current["playbackPositionSeconds"], 12)
        self.assertFalse(current["playbackPaused"])
        status, current, _ = self.request(endpoint + "/progress", "POST",
                                           {"positionSeconds": 13, "paused": False,
                                            "clientBuffering": True, "generation": fresh["generation"]}, self.token)
        self.assertEqual(status, 200)
        self.assertTrue(current["clientBuffering"])
        self.assertEqual(current["playbackPositionSeconds"], 13)

    def test_evicted_cache_ranges_require_session_seek(self):
        initial = self.create()
        self.assertEqual(self.request(initial["streamUrl"])[1], OUTPUT)
        generation = self.server.manager.sessions[initial["id"]].generation
        # Model an already reclaimed interval. The physical sparse-file tests
        # verify Windows hole punching; this verifies the HTTP boundary never
        # exposes those holes as apparently valid video bytes.
        with generation.reader_lock:
            generation.cache.header_bytes = 4
            generation.cache.evicted_before = 20
        for headers in ({}, {"Range": "bytes=4-7"}, {"Range": "bytes=0-20"}):
            with self.subTest(headers=headers):
                status, body, _ = self.request(initial["streamUrl"], headers=headers)
                self.assertEqual(status, 410)
                self.assertEqual(body["error"], "stream_cache_evicted")
        for start, end in ((0, 3), (20, len(OUTPUT) - 1)):
            status, media, headers = self.request(initial["streamUrl"], headers={"Range": f"bytes={start}-{end}"})
            self.assertEqual((status, media), (206, OUTPUT[start:end + 1]))
            self.assertEqual(headers["Accept-Ranges"], "none")
        self.assertEqual(self.request(initial["streamUrl"], method="HEAD")[0], 200)
        with generation.reader_lock:
            self.assertEqual(generation.readers, {})

    def test_metadata_cache_revalidates_after_seek_and_addon_replacement(self):
        self.fixture.media_etag = '"fixture-original"'
        initial = self.create()
        manager = self.server.manager
        calls = []

        def obtain(session):
            generation = session.generation
            def probe():
                # Simulate ffprobe's input read through the authenticated proxy.
                self.assertEqual(self.request(manager.source_url(generation, 0))[1], MEDIA)
                calls.append(generation.id)
                return {"streams": [{"index": 0, "codec_type": "video"}], "width": 1920}
            return manager._probe_metadata(session, generation, probe, generation.cancelled)

        session = manager.sessions[initial["id"]]
        self.assertFalse(obtain(session)[1])
        manager.seek(session.id, session.owner, 7, session.generation.id)
        self.assertTrue(obtain(session)[1])
        # Changing a processing chain creates another session for the same
        # exact authorized source; its metadata is reusable after revalidation.
        replacement = self.create(profileId="rgb")
        session = manager.sessions[replacement["id"]]
        self.assertTrue(obtain(session)[1])
        self.fixture.media_etag = '"fixture-replaced"'
        self.assertFalse(obtain(session)[1])
        self.assertEqual(len(calls), 2)

    def test_unavailable_preset_does_not_interrupt_current_playback(self):
        initial = self.create()
        self.server.manager.profiles_provider = lambda _: [*PROFILES, {"id": "unsupported", "available": False,
                                                                      "unavailableReason": "Needs an additional backend"}]
        status, body, _ = self.request("/api/sessions", "POST", {"sourceUrl": self.source, "profileId": "unsupported"}, self.token)
        self.assertEqual((status, body["error"]), (400, "profile_unavailable"))
        self.assertEqual(self.request(initial["streamUrl"])[1], OUTPUT)

    def test_subtitle_bundle_preserves_source_clock_and_ranges(self):
        subtitle_url = self.source.replace("/stream?", "/source/Subtitles/1/Stream.ass?")
        initial = self.create(startSeconds=7, subtitleUrls=[subtitle_url])
        generation = self.server.manager.sessions[initial["id"]].generation
        self.assertEqual(len(generation.source_urls), 2)
        generation.worker.thread.join(timeout=2)
        ready = self.request(f"/api/sessions/{initial['id']}", token=self.token)[1]
        self.assertEqual(ready["subtitleState"], "ready")
        self.assertEqual(len(ready["subtitleUrls"]), 1)
        self.assertEqual(initial["subtitleTimeBase"], "source")
        self.assertEqual(initial["subtitleDelaySeconds"], -7)
        bundle = ready["subtitleUrls"][0]
        self.assertEqual(self.request(bundle)[1], SUBTITLES)
        status, media, headers = self.request(bundle, headers={"Range": "bytes=4-7"})
        self.assertEqual((status, media), (206, SUBTITLES[4:8]))
        self.assertEqual(headers["Content-Range"], f"bytes 4-7/{len(SUBTITLES)}")
        self.assertEqual(self.request(bundle, method="HEAD")[0], 200)
        self.request(f"/api/sessions/{initial['id']}/seek", "POST", {"seconds": 12}, self.token)
        self.assertEqual(self.request(bundle)[0], 404)

    def test_subtitle_urls_publish_only_after_ready_without_holding_video_eof(self):
        release_bundle = threading.Event()
        video_eof = threading.Event()

        def blocked_bundle(worker):
            worker.output_path.write_bytes(OUTPUT)
            worker.data.update(state="running", videoComplete=True, bytesReady=len(OUTPUT))
            video_eof.set()
            while not release_bundle.wait(.01):
                if worker.stopped.is_set():
                    return
            worker.output_path.with_name("subtitles.mkv").write_bytes(SUBTITLES)
            worker.data.update(subtitleBundleReady=True, state="complete")

        subtitle_url = self.source.replace("/stream?", "/source/Subtitles/1/Stream.ass?")
        try:
            with patch.object(FakeWorker, "_write", blocked_bundle):
                initial = self.create(startSeconds=7, subtitleUrls=[subtitle_url])
            self.assertTrue(video_eof.wait(2))
            for response in (initial, self.request(f"/api/sessions/{initial['id']}", token=self.token)[1]):
                self.assertEqual(response["subtitleUrls"], [])
                self.assertEqual(response["subtitleState"], "preparing")
                self.assertFalse(response["processing"]["subtitleBundleReady"])
                self.assertEqual((response["subtitleTimeBase"], response["subtitleDelaySeconds"]), ("source", -7))
            # A complete video response may close even though the bundle still
            # requires a complete source scan on the background thread.
            self.assertEqual(self.request(initial["streamUrl"])[1], OUTPUT)
            self.assertFalse(release_bundle.is_set())
            release_bundle.set()
            generation = self.server.manager.sessions[initial["id"]].generation
            generation.worker.thread.join(timeout=2)
            ready = self.request(f"/api/sessions/{initial['id']}", token=self.token)[1]
            self.assertEqual(ready["subtitleState"], "ready")
            self.assertTrue(ready["processing"]["subtitleBundleReady"])
            self.assertEqual(len(ready["subtitleUrls"]), 1)
            self.assertEqual((ready["subtitleTimeBase"], ready["subtitleDelaySeconds"]), ("source", -7))
            self.assertEqual(self.request(ready["subtitleUrls"][0])[1], SUBTITLES)
        finally:
            release_bundle.set()

    def test_paused_stream_waits_beyond_normal_producer_idle_timeout(self):
        initial = self.create()
        self.assertEqual(self.request(initial["streamUrl"])[1], OUTPUT)
        worker = FakeWorker.instances[-1]
        worker.data["state"] = "running"
        self.server.config.stream_wait_seconds = 0.1
        self.request(f"/api/sessions/{initial['id']}/pause", "POST", {"paused": True}, self.token)
        with ThreadPoolExecutor(max_workers=1) as pool:
            response = pool.submit(self.request, initial["streamUrl"])
            try:
                time.sleep(0.35)
                self.assertFalse(response.done(), "A paused producer must not expire the live response")
            finally:
                worker.data["state"] = "complete"
            self.assertEqual(response.result(timeout=3)[1], OUTPUT)

    def test_source_proxy_hides_credentials_and_preserves_ranges(self):
        self.create()
        worker = FakeWorker.instances[-1]
        self.assertNotIn("DO_NOT_LOG", worker.source_url)
        status, media, headers = self.request(worker.source_url, headers={"Range": "bytes=5-9"})
        self.assertEqual((status, media), (206, MEDIA[5:10]))
        self.assertEqual(headers["Content-Range"], f"bytes 5-9/{len(MEDIA)}")
        self.assertEqual(headers["Connection"], "close")
        self.assertEqual(self.request(worker.source_url, method="HEAD")[0], 200)

    def test_source_proxy_rejects_redirect_and_manifest_without_following(self):
        for item in ("redirect", "manifest"):
            with self.subTest(item=item):
                self.create(sourceUrl=self.source.replace("/test/", f"/{item}/"))
                worker = FakeWorker.instances[-1]
                status, body, _ = self.request(worker.source_url)
                self.assertEqual(status, 502)
                self.assertNotIn("169.254", json.dumps(body))
        # The redirect is never followed. The manifest is refused after the
        # proxy's two-byte size probe plus its first read of the real range.
        paths = [hit.split("?")[0] for hit in self.fixture.hits]
        self.assertEqual(paths.count("/Videos/redirect/stream"), 1)
        self.assertEqual(set(paths), {"/Videos/redirect/stream", "/Videos/manifest/stream"})

    def test_no_source_secret_or_capability_in_access_logs(self):
        output = io.StringIO()
        handler = logging.StreamHandler(output)
        logger = logging.getLogger("jellyfin_upscale_bridge")
        previous = logger.level
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)
        try:
            response = self.create()
            self.request(FakeWorker.instances[-1].source_url)
            self.request(response["streamUrl"])
        finally:
            logger.removeHandler(handler)
            logger.setLevel(previous)
        logs = output.getvalue()
        self.assertNotIn("DO_NOT_LOG_THIS_JELLYFIN_SECRET", logs)
        self.assertNotIn(self.token, logs)
        self.assertNotIn(urlsplit(response["streamUrl"]).path.split("/")[3], logs)

    def test_bad_numbers_and_unknown_profile_fail_before_worker(self):
        count = len(FakeWorker.instances)
        for value in (-1, float("nan"), float("inf"), True, "12"):
            status, _, _ = self.request("/api/sessions", "POST", {"sourceUrl": self.source, "startSeconds": value}, self.token)
            self.assertEqual(status, 400)
        status, _, _ = self.request("/api/sessions", "POST", {"sourceUrl": self.source, "profileId": "missing"}, self.token)
        self.assertEqual(status, 400)
        self.assertEqual(len(FakeWorker.instances), count)


if __name__ == "__main__":
    unittest.main()
