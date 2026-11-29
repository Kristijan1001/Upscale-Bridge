"""Authenticated local bridge API with one isolated media worker at a time.

Run with ``python -m pc.service`` from the project directory. Playback timestamps
are relative to each generated stream; startSeconds identifies its source offset.
The source proxy is loopback-only, hides Jellyfin credentials from worker command
lines, pins requests to the configured Jellyfin listener and rejects redirects.
"""

import argparse
from collections import defaultdict, deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.client import HTTPException, IncompleteRead
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import uuid

try:
    from . import __version__
    from .config import BridgeConfig, discover_lan_address, load_config, parse_origin, save_buffer_settings, write_config
    from .sparse_cache import SparseCache
    from .source_metadata import SourceMetadataCache, source_identity
    from .subtitles import SharedSubtitleJob
    from . import desktop_player
except ImportError:
    __version__ = "0.1.0"
    from config import BridgeConfig, discover_lan_address, load_config, parse_origin, save_buffer_settings, write_config
    from sparse_cache import SparseCache
    from source_metadata import SourceMetadataCache, source_identity
    from subtitles import SharedSubtitleJob
    import desktop_player


LOGGER = logging.getLogger("jellyfin_upscale_bridge")
MAX_BODY = 64 * 1024
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
# Private owner asset, served only after normal tablet pairing authentication.
# No request parameter can turn this endpoint into an arbitrary file reader.
OWNED_LSFG_LIBRARY = Path(r"C:\Program Files (x86)\Steam\steamapps\common\Lossless Scaling\Lossless.dll")
MAX_LSFG_LIBRARY_BYTES = 128 * 1024 * 1024
# Desktop handoff sources are chosen by the engine from desktop MPV, never by
# a request. Local files are served by the loopback source proxy under this
# internal marker; the tablet only ever receives an opaque handoff token.
LOCAL_SOURCE_PREFIX = "local-file:"
# Online streams desktop MPV opened (TorBox CDN etc.). Same source proxy, but
# redirects are followed like MPV does; the URL never leaves the engine.
REMOTE_SOURCE_PREFIX = "desktop-url:"
# A video stored on the paired tablet, served by the tablet app itself. Only
# accepted when the URL points back at the requesting device; no redirects.
TABLET_SOURCE_PREFIX = "tablet-url:"
TABLET_SOURCE_PATH = re.compile(r"/[A-Za-z0-9_-]{16,64}/media")
MAX_DESKTOP_SOURCES = 8
# An idle live stream (tablet paused, render reserve full) sends no bytes, and
# the tablet's player drops a connection after ~60 s without data, discarding
# the whole reserve. Every few idle seconds send an EBML Void element: valid
# filler anywhere between Matroska elements, skipped by demuxers.
STREAM_KEEPALIVE_SECONDS = 10.0
CLIENT_GONE_SECONDS = 120.0  # no tablet contact for this long: end the session
MATROSKA_VOID = b"\xec\x81\x00"  # ID 0xEC, size 1, one zero byte



class ApiError(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message
        super().__init__(message)


def scrub_error(value):
    if value is None:
        return None
    text = str(value)[:2000]
    text = re.sub(r"https?://[^\s\"'<>]+", "[media URL]", text, flags=re.I)
    text = re.sub(r"(?i)(api_key|access_token|authorization|token)\s*[=:]\s*[^\s&,;]+", r"\1=[redacted]", text)
    return text


def private_directory(path):
    directory = Path(path).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    if os.name == "nt":
        user = os.environ.get("USERNAME")
        domain = os.environ.get("USERDOMAIN")
        principal = f"{domain}\\{user}" if domain and user else user
        if not principal:
            raise RuntimeError("Cannot determine the Windows account for private storage")
        result = subprocess.run(
            ["icacls.exe", str(directory), "/inheritance:r", "/grant:r", f"{principal}:(OI)(CI)F"],
            capture_output=True, text=True, errors="replace", timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode:
            raise RuntimeError("Cannot restrict bridge private storage to the current Windows account")
    return directory


class PairingAuthority:
    def __init__(self, config, on_code=None, clock=time.monotonic, protect=True):
        self.config, self.clock = config, clock
        self.directory = private_directory(config.private_dir) if protect else Path(config.private_dir)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "devices.json"
        self.on_code = on_code
        self.lock = threading.RLock()
        self.attempts = defaultdict(deque)
        self.devices = {}
        if self.path.exists():
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            self.devices = saved.get("devices", {})
            if not isinstance(self.devices, dict):
                raise ValueError("Private device storage is invalid")
        self.code, self.expires = "", 0.0
        self._new_code()

    def _new_code(self):
        self.code = f"{secrets.randbelow(1_000_000):06d}"
        self.expires = self.clock() + self.config.pairing_code_seconds
        code_file = self.directory / "pairing-code.txt"
        code_file.write_text(self.code + "\n", encoding="utf-8")
        os.chmod(code_file, 0o600)
        if self.on_code:
            self.on_code(self.code)

    def current_code(self):
        with self.lock:
            if self.clock() >= self.expires:
                self._new_code()
            return self.code

    def pair(self, code, device_name, remote_ip):
        with self.lock:
            now = self.clock()
            attempts = self.attempts[remote_ip]
            while attempts and attempts[0] <= now - 60:
                attempts.popleft()
            if len(attempts) >= self.config.pairing_attempts_per_minute:
                raise ApiError(429, "pairing_rate_limited", "Too many pairing attempts; retry in one minute")
            attempts.append(now)
            expected = self.current_code()
            if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code) or not hmac.compare_digest(code, expected):
                raise ApiError(401, "invalid_pairing_code", "The pairing code is invalid or expired")
            name = str(device_name or "Android tablet").strip()[:80]
            token = secrets.token_urlsafe(32)
            digest = hashlib.sha256(token.encode("ascii")).hexdigest()
            self.devices[digest] = {"name": name, "createdUnix": int(time.time())}
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"devices": self.devices}, indent=2), encoding="utf-8")
            os.chmod(temporary, 0o600)
            temporary.replace(self.path)
            self._new_code()  # A successful code is single-use.
            return token

    def authenticate(self, authorization):
        if not authorization or not authorization.startswith("Bearer "):
            raise ApiError(401, "pairing_required", "Pair this device with the PC bridge")
        token = authorization[7:]
        if not TOKEN_RE.fullmatch(token):
            raise ApiError(401, "invalid_token", "The bridge pairing token is invalid")
        digest = hashlib.sha256(token.encode("ascii")).hexdigest()
        with self.lock:
            if digest not in self.devices:
                raise ApiError(401, "invalid_token", "The bridge pairing token is invalid")
        return digest


class SourcePolicy:
    """Only media on explicitly listed aliases of one fixed Jellyfin listener."""

    def __init__(self, config):
        self.base = urlsplit(config.jellyfin_base_url)
        self.origins = {parse_origin(value) for value in config.allowed_jellyfin_origins}

    def normalize(self, value, subtitle=False):
        if not isinstance(value, str) or not value or len(value) > 16384:
            raise ApiError(400, "invalid_source_url", "A Jellyfin media URL is required")
        if any(ord(char) < 32 or ord(char) == 127 for char in value) or "\\" in value:
            raise ApiError(400, "invalid_source_url", "The media URL contains invalid characters")
        try:
            parsed = urlsplit(value)
            if parsed.username is not None or parsed.password is not None or parsed.fragment:
                raise ValueError("Credentials or fragments are forbidden")
            origin = (parsed.scheme.lower(), (parsed.hostname or "").lower(), parsed.port or (443 if parsed.scheme.lower() == "https" else 80))
        except ValueError:
            raise ApiError(400, "invalid_source_url", "The media URL is malformed") from None
        if origin not in self.origins:
            raise ApiError(400, "source_not_allowed", "The media URL must use the configured Jellyfin server and port")
        decoded_path = parsed.path
        for _ in range(3):
            decoded_path = unquote(decoded_path)
            if "\\" in decoded_path or any(part in (".", "..") for part in decoded_path.split("/")):
                raise ApiError(400, "source_path_not_allowed", "Media paths cannot contain traversal segments")
        if not (re.match(r"^/(?:videos|audio)/[^/]+/", parsed.path, re.I)
                or re.fullmatch(r"/items/[^/]+/download", parsed.path, re.I)):
            raise ApiError(400, "source_path_not_allowed", "Only Jellyfin media and subtitle URLs are accepted")
        path, query = parsed.path, parsed.query
        main_stream = re.fullmatch(r"/videos/([^/]+)/(?:stream(?:\.[a-z0-9]+)?|master\.m3u8|main\.m3u8)", path, re.I)
        if main_stream and not subtitle:
            # Upscale the selected original, never a previous Jellyfin transcode.
            path = f"/Videos/{main_stream.group(1)}/stream"
            keep = {"api_key", "mediasourceid", "deviceid", "playsessionid", "access_token"}
            params = [(key, item) for key, item in parse_qsl(query, keep_blank_values=True) if key.lower() in keep]
            params.append(("static", "true"))
            query = urlencode(params)
        elif not subtitle and path.lower().endswith((".m3u8", ".mpd")):
            raise ApiError(400, "manifest_not_supported", "Use the Jellyfin original media stream for PC processing")
        return urlunsplit((self.base.scheme, self.base.netloc, path, query, ""))


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass
class Generation:
    id: str
    token: str
    source_token: str
    output_path: Path
    source_urls: list
    start_seconds: float
    worker: object = None
    cancelled: threading.Event = field(default_factory=threading.Event)
    forced_error: str = ""
    bytes_served: int = 0
    cache: object = None
    readers: dict = field(default_factory=dict)
    reader_lock: object = field(default_factory=threading.RLock, repr=False)
    source_only: bool = False
    subtitle_key: str = ""
    source_sizes: dict = field(default_factory=dict, repr=False)
    source_identities: dict = field(default_factory=dict, repr=False)
    source_identity_lock: object = field(default_factory=threading.RLock, repr=False)


@dataclass
class Session:
    id: str
    owner: str
    title: str
    profile: dict
    source_urls: list
    audio_index: object
    subtitle_index: object
    generation: Generation = None
    created: float = field(default_factory=time.monotonic)
    touched: float = field(default_factory=time.monotonic)
    playback_position: object = None
    playback_paused: bool = False
    client_buffering: bool = True
    processing_paused: bool = False
    subtitle_key: str = ""
    subtitle_names: list = field(default_factory=list)
    desktop: dict = None  # handoff token, desktop player identity and path


@dataclass
class SubtitleCacheEntry:
    job: object
    source_generation: Generation


def numeric_seconds(value, name="seconds"):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value < 0 or value > 1_000_000_000:
        raise ApiError(400, "invalid_seconds", f"{name} must be a finite non-negative number")
    return float(value)


def stream_index(value, name):
    if value is None:
        return None
    maximum = 10032 if name == "subtitleStreamIndex" else 10000
    if isinstance(value, bool) or not isinstance(value, int) or not -1 <= value <= maximum:
        raise ApiError(400, "invalid_track", f"{name} is invalid")
    return value


class SessionManager:
    def __init__(self, config, worker_factory=None, profiles_provider=None, desktop=None):
        self.config = config
        self.policy = SourcePolicy(config)
        self.worker_factory = worker_factory
        self.profiles_provider = profiles_provider
        # current() / pause_and_read(player) / return_to(player, path, seconds)
        self.desktop = desktop or desktop_player
        self.desktop_sources = {}
        self.work_dir = Path(config.work_dir).resolve()
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.operation = threading.Lock()
        self.sessions = {}
        self.generations = {}
        self.subtitle_jobs = {}
        self.source_metadata = SourceMetadataCache()
        self.subtitle_cache_dir = (Path(config.private_dir).resolve() / "subtitle-cache")
        self.subtitle_cache_dir.mkdir(parents=True, exist_ok=True)
        self._next_subtitle_prune = 0.0
        self.active = None
        self.port = config.port
        self.closed = threading.Event()
        self.retired = []
        self.monitor = threading.Thread(target=self._monitor, name="bridge-session-monitor", daemon=True)
        self.monitor.start()

    def profiles(self):
        if self.profiles_provider:
            return self.profiles_provider(self.config.worker_config())
        try:
            from .profiles import list_profiles
        except ImportError:
            from profiles import list_profiles
        return list_profiles(self.config.worker_config())

    def set_buffer_settings(self, render_seconds, playback_seconds, processed_cache_mib=None):
        """PC Settings only: persist pacing, tablet cache and disk history."""
        with self.operation:
            save_buffer_settings(self.config, render_seconds, playback_seconds, processed_cache_mib)
            with self.lock:
                session = self.sessions.get(self.active)
                generation = session.generation if session else None
                worker = generation.worker if generation and not generation.cancelled.is_set() else None
            if worker is not None:
                setter = getattr(worker, "set_render_reserve", None)
                if setter is not None:
                    setter(self.config.render_ahead_seconds)
            if generation and not generation.cancelled.is_set() and generation.cache is not None:
                # Same lock order as periodic reclaim and HTTP reader admission.
                # A smaller allowance only removes bytes consumed by all readers.
                with generation.reader_lock:
                    generation.cache.set_retention(self.config.cache_retain_bytes)
                    consumed = min(generation.readers.values()) if generation.readers else None
                    generation.cache.reclaim(consumed)

    def _factory(self):
        if self.worker_factory:
            return self.worker_factory
        try:
            from .worker import Worker
        except ImportError:
            from worker import Worker
        return Worker

    def public_base(self):
        return self.config.public_base_url or f"http://{discover_lan_address()}:{self.port}"

    def source_url(self, generation, index):
        return f"http://127.0.0.1:{self.port}/source/{generation.id}/{generation.source_token}/{index}"

    @staticmethod
    def _subtitle_key(owner, sources):
        # Full normalized URLs (including authorization) distinguish accounts,
        # but only this digest is persisted in a private cache directory name.
        return hashlib.sha256(json.dumps([owner, sources], separators=(",", ":")).encode()).hexdigest()

    def _subtitle_bundle_for(self, session, probe, destination, waiter_stop):
        if waiter_stop.is_set() or self.closed.is_set():
            raise InterruptedError("Subtitle preparation was cancelled")
        key = session.subtitle_key or self._subtitle_key(session.owner, session.source_urls)
        with self.lock:
            if waiter_stop.is_set() or self.closed.is_set():
                raise InterruptedError("Subtitle preparation was cancelled")
            entry = self.subtitle_jobs.get(key)
            if entry and entry.job.done.is_set() and entry.job.error:
                entry.source_generation.cancelled.set()
                self.generations.pop(entry.source_generation.id, None)
                self.subtitle_jobs.pop(key, None)
                entry = None
            if entry is None:
                path = self.subtitle_cache_dir / key / "subtitles.mkv"
                lease = Generation(uuid.uuid4().hex, secrets.token_urlsafe(32), secrets.token_urlsafe(32), path, list(session.source_urls), 0, source_only=True)
                config = self.config.worker_config()
                config.setdefault("subtitle_prepare_timeout_seconds", 180)
                config.setdefault("subtitle_bundle_max_bytes", 256 * 1024**2)
                urls = [self.source_url(lease, index) for index in range(len(lease.source_urls))]
                entry = SubtitleCacheEntry(SharedSubtitleJob(config, urls, path, probe), lease)
                self.generations[lease.id] = lease
                self.subtitle_jobs[key] = entry
            entry.job.touched = time.monotonic()
        try:
            entry.job.start()
        except Exception:
            self._cancel_subtitle_job(key)
            raise
        return entry.job.wait_copy(destination, waiter_stop)

    def _cancel_subtitle_job(self, key):
        with self.lock:
            entry = self.subtitle_jobs.get(key)
            if entry is None or entry.job.done.is_set():
                return
            self.subtitle_jobs.pop(key, None)
            self.generations.pop(entry.source_generation.id, None)
            entry.source_generation.cancelled.set()
        entry.job.stop()

    def _prune_subtitle_cache(self):
        now = time.monotonic()
        if now < self._next_subtitle_prune:
            return
        self._next_subtitle_prune = now + 30
        with self.lock:
            active = {session.subtitle_key for session in self.sessions.values()}
            for entry in self.subtitle_jobs.values():
                if entry.job.done.is_set():
                    entry.source_generation.cancelled.set()
                    self.generations.pop(entry.source_generation.id, None)
            candidates = []
            total = 0
            for directory in self.subtitle_cache_dir.iterdir():
                if not directory.is_dir() or not re.fullmatch(r"[a-f0-9]{64}", directory.name):
                    continue
                size = sum(path.stat().st_size for path in directory.iterdir() if path.is_file())
                total += size
                entry = self.subtitle_jobs.get(directory.name)
                busy = entry and (not entry.job.done.is_set() or entry.job.waiters)
                touched = entry.job.touched if entry else now - max(0, time.time() - directory.stat().st_mtime)
                candidates.append((touched, directory, size, busy))
            remaining = len(candidates)
            low_disk = shutil.disk_usage(self.subtitle_cache_dir).free < self.config.min_free_disk_bytes
            for touched, directory, size, busy in sorted(candidates, key=lambda item: item[0]):
                if directory.name in active or busy:
                    continue
                if remaining <= 4 and total <= 256 * 1024**2 and now - touched < 1800 and not low_disk:
                    continue
                candidate = directory.resolve()
                if candidate.parent != self.subtitle_cache_dir.resolve():
                    continue
                try:
                    shutil.rmtree(candidate)
                except FileNotFoundError:
                    pass
                except OSError:
                    continue
                self.subtitle_jobs.pop(directory.name, None)
                remaining -= 1
                total -= size

    def _new_generation(self, session, seconds):
        identifier = uuid.uuid4().hex
        output = self.work_dir / identifier / "stream.mkv"
        output.parent.mkdir(parents=True)
        generation = Generation(identifier, secrets.token_urlsafe(32), secrets.token_urlsafe(32), output, list(session.source_urls), seconds)
        generation.subtitle_key = session.subtitle_key
        generation.cache = SparseCache(output, self.config.cache_header_bytes, self.config.cache_retain_bytes)
        worker_config = self.config.worker_config()
        worker_config["subtitle_names"] = list(session.subtitle_names)
        worker_config["subtitle_bundle_provider"] = lambda probe, path, stop: self._subtitle_bundle_for(session, probe, path, stop)
        worker_config["source_probe_provider"] = lambda probe, stop: self._probe_metadata(session, generation, probe, stop)
        worker = self._factory()(
            worker_config, session.profile, self.source_url(generation, 0), output,
            start_seconds=seconds, audio_stream_index=session.audio_index,
            subtitle_stream_index=session.subtitle_index,
            subtitle_urls=[self.source_url(generation, index) for index in range(1, len(generation.source_urls))],
        )
        generation.worker = worker
        with self.lock:
            session.generation = generation
            session.client_buffering = True
            self.generations[identifier] = generation
            session.touched = time.monotonic()
        try:
            worker.start()
            self._update_flow(session)
        except Exception as error:
            generation.forced_error = "The media worker could not start: " + scrub_error(error)
            generation.cancelled.set()
            raise ApiError(500, "worker_start_failed", generation.forced_error) from None
        return generation

    def _probe_metadata(self, session, generation, probe, stop):
        key = self._subtitle_key(session.owner, session.source_urls)

        def identity(revalidate):
            if stop.is_set() or generation.cancelled.is_set():
                raise InterruptedError("Source probing was cancelled")
            if revalidate:
                # HEAD goes through the same pinned, authenticated, no-redirect
                # proxy as ffprobe. A short failure falls back to a fresh probe.
                request = Request(self.source_url(generation, 0), method="HEAD")
                opener = build_opener(ProxyHandler({}), NoRedirects())
                try:
                    with opener.open(request, timeout=2) as response:
                        if response.status != 200:
                            return None
                except (OSError, HTTPException):
                    return None
            with generation.source_identity_lock:
                return generation.source_identities.get(0)

        return self.source_metadata.get_or_probe(key, probe, identity, stop)

    def _desktop_source_for(self, player):
        """Map what desktop MPV opened to a worker source, or explain why not."""
        path = player.get("stream") or player["path"]
        if "://" in path:
            parts = urlsplit(path)
            if parts.scheme.lower() in ("http", "https") and parts.hostname:
                try:
                    return self.policy.normalize(path)  # this PC's Jellyfin: original media
                except ApiError:
                    pass
                if parts.path.lower().endswith((".m3u8", ".mpd")):
                    raise ApiError(422, "desktop_source_unsupported",
                                   "Live/segmented streams (HLS or DASH, like Twitch) can't be continued on the tablet yet.")
                return REMOTE_SOURCE_PREFIX + path
            raise ApiError(422, "desktop_source_unsupported",
                           "MPV hasn't resolved this entry to a direct stream, so it can't be continued on the tablet.")
        candidate = Path(path)
        if not candidate.is_absolute() or not candidate.is_file():
            raise ApiError(422, "desktop_file_missing", "The desktop video file is not available to the PC engine")
        return LOCAL_SOURCE_PREFIX + str(candidate.resolve())

    def desktop_playback(self):
        """What desktop MPV is playing: title and times only, never its path."""
        try:
            player = self.desktop.current()
        except Exception:
            LOGGER.warning("Desktop player lookup failed")
            player = None
        if player is None:
            return {"available": False}
        try:
            self._desktop_source_for(player)
            supported, reason = True, None
        except ApiError as error:
            supported, reason = False, error.message
        return {"available": True, "supported": supported, "reason": reason,
                "title": player["title"], "positionSeconds": round(player["positionSeconds"], 3),
                "durationSeconds": player["durationSeconds"], "paused": player["paused"]}

    def _desktop_handoff(self, owner, body):
        """Resolve a tablet handoff to a PC-chosen source.

        desktopHandoff: take the video desktop MPV is playing now, pause it, and
        start from its exact position and selected tracks. desktopSource: reuse an
        earlier handoff's token (track/preset changes and seeks re-create the
        session), even if desktop MPV has moved on since.
        """
        token = body.get("desktopSource")
        if token is not None:
            if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{32}", token):
                raise ApiError(400, "invalid_desktop_source", "The desktop video reference is invalid")
            with self.lock:
                entry = self.desktop_sources.get(token)
            if entry is None or not hmac.compare_digest(entry["owner"], owner):
                raise ApiError(404, "desktop_source_not_found", "This desktop video is no longer available. Continue it again from the PC.")
            index = body.get("playlistIndex")
            if index is None:
                return entry, None
            # Next/previous episode from the PC playlist, started from 0. Desktop
            # MPV only switches on tablet exit (see delete), except for entries
            # only its scripts can resolve (torbox://...), opened there paused.
            if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < 100000:
                raise ApiError(400, "invalid_playlist_index", "The playlist entry is invalid")
            try:
                player = self.desktop.resolve_entry(dict(entry["player"]), index)
            except Exception:
                raise ApiError(409, "desktop_entry_failed", "The PC player couldn't open that playlist entry") from None
            return self._remember_desktop(owner, player), {
                "seconds": 0.0, "audio": player.get("audioStreamIndex"), "subtitle": player.get("subtitleStreamIndex")}
        try:
            player = self.desktop.current()
        except Exception:
            player = None
        if player is None:
            raise ApiError(404, "desktop_not_playing", "Nothing is playing in MPV on the PC")
        source = self._desktop_source_for(player)
        expected = body.get("expectTitle")
        if isinstance(expected, str) and expected and expected != player["title"]:
            # Tablet reconnecting after an engine restart, but the PC moved on.
            raise ApiError(409, "desktop_changed", "The PC is playing something else now. Continue it again from the PC.")
        try:
            position = self.desktop.pause_and_read(player)
        except Exception:
            raise ApiError(409, "desktop_player_changed", "The PC player changed. Try again.") from None
        resume = body.get("resumeSeconds")
        if isinstance(resume, (int, float)) and not isinstance(resume, bool) and math.isfinite(resume) and resume >= 0:
            position = resume  # reconnect: continue where the tablet was, not where the PC paused
        return self._remember_desktop(owner, player, source), {
            "seconds": max(0.0, float(position)), "audio": player.get("audioStreamIndex"),
            "subtitle": player.get("subtitleStreamIndex")}

    def _remember_desktop(self, owner, player, source=None):
        entry = {"token": uuid.uuid4().hex, "owner": owner, "source": source or self._desktop_source_for(player),
                 "title": player["title"], "player": {"pid": player["pid"], "ipc": player["ipc"]},
                 "path": player["path"], "playlist": list(player.get("playlist") or []),
                 "playlistIndex": player.get("playlistIndex", -1)}
        with self.lock:
            self.desktop_sources[entry["token"]] = entry
            while len(self.desktop_sources) > MAX_DESKTOP_SOURCES:
                self.desktop_sources.pop(next(iter(self.desktop_sources)))
        return entry

    @staticmethod
    def _tablet_source(value, client):
        """A tablet-local video served by the requesting tablet's own app."""
        if not isinstance(value, str) or len(value) > 512:
            raise ApiError(400, "invalid_tablet_source", "The tablet video address is invalid")
        try:
            parts = urlsplit(value)
            host = ipaddress.ip_address(parts.hostname or "")
            requester = ipaddress.ip_address(client or "")
            port = parts.port
        except ValueError:
            raise ApiError(400, "invalid_tablet_source", "The tablet video address is invalid") from None
        if (parts.scheme != "http" or host != requester or not port or parts.query or parts.fragment
                or parts.username or parts.password or not TABLET_SOURCE_PATH.fullmatch(parts.path)):
            raise ApiError(400, "invalid_tablet_source", "The tablet video must be served by the tablet that requests it")
        return TABLET_SOURCE_PREFIX + value

    def _requested_source(self, value):
        """A media URL opened on the paired tablet: this PC's Jellyfin keeps its
        strict policy; any other direct HTTP(S) link is fetched by the PC."""
        try:
            return self.policy.normalize(value)
        except ApiError as error:
            if error.code != "source_not_allowed":
                raise
        parts = urlsplit(value)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            raise ApiError(400, "invalid_source_url", "Only direct http(s) video links can be played")
        if parts.path.lower().endswith((".m3u8", ".mpd")):
            raise ApiError(422, "source_unsupported", "Live/segmented streams (HLS or DASH) can't be processed yet")
        host = parts.hostname.lower()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        # Never let a link reach services that exist only on this PC.
        if host == "localhost" or host.endswith(".localhost") or (address is not None and (
                address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast)):
            raise ApiError(400, "source_not_allowed", "That address is only reachable on the PC itself")
        return REMOTE_SOURCE_PREFIX + value

    def create(self, owner, body, client=None):
        desktop_request = body.get("desktopHandoff") is True or "desktopSource" in body
        if "tabletSource" in body:
            if desktop_request or body.get("sourceUrl") or body.get("subtitleUrls") or body.get("selectedSubtitleUrls"):
                raise ApiError(400, "invalid_tablet_source", "A tablet video cannot also name another source")
            source = self._tablet_source(body.get("tabletSource"), client)
        elif desktop_request:
            if body.get("sourceUrl") or body.get("subtitleUrls") or body.get("selectedSubtitleUrls"):
                raise ApiError(400, "invalid_desktop_handoff", "A desktop handoff cannot also name a media URL")
            # Resolved after the preset is validated, so a bad preset never
            # pauses the PC. The placeholder is never used as a source.
            source = None
        else:
            source = self._requested_source(body.get("sourceUrl"))
        subtitle_urls = body.get("subtitleUrls", [])
        if not isinstance(subtitle_urls, list) or len(subtitle_urls) > 32:
            raise ApiError(400, "invalid_subtitles", "subtitleUrls must be a list of at most 32 Jellyfin URLs")
        sources = [source] + [self.policy.normalize(url, subtitle=True) for url in subtitle_urls]
        subtitle_names = body.get("subtitleNames", [])
        selected_subtitles = body.get("selectedSubtitleUrls", [])
        if not isinstance(subtitle_names, list) or len(subtitle_names) > 32 or any(not isinstance(name, str) for name in subtitle_names):
            raise ApiError(400, "invalid_subtitles", "Subtitle names must match the external subtitle list")
        if not isinstance(selected_subtitles, list) or len(selected_subtitles) > 32:
            raise ApiError(400, "invalid_subtitles", "Selected subtitle URLs must be a list")
        subtitle_names = [(subtitle_names[index] if index < len(subtitle_names) else "")[:200] for index in range(len(subtitle_urls))]
        selected_subtitles = [self.policy.normalize(url, subtitle=True) for url in selected_subtitles]
        profiles = self.profiles()
        if "profileIds" in body:
            try:
                from .profiles import compose_profiles
            except ImportError:
                from profiles import compose_profiles
            try:
                profile = compose_profiles(self.config.worker_config(), body["profileIds"], body.get("quality"), catalog=profiles)
            except ValueError as error:
                raise ApiError(400, "invalid_profile_composition", str(error)) from None
        else:
            default_profile = next((item for item in profiles if item.get("default")), profiles[0] if profiles else None)
            profile_id = body.get("profileId") or (default_profile["id"] if default_profile else None)
            profile = next((item for item in profiles if item["id"] == profile_id), None)
            if profile is None:
                raise ApiError(400, "unknown_profile", "Choose one of the profiles returned by this PC")
            if not profile.get("available", True):
                raise ApiError(400, "profile_unavailable", profile.get("unavailableReason", "This preset is unavailable on this PC"))
        seconds = numeric_seconds(body.get("startSeconds", 0), "startSeconds")
        audio = stream_index(body.get("audioStreamIndex"), "audioStreamIndex")
        subtitle = stream_index(body.get("subtitleStreamIndex"), "subtitleStreamIndex")
        desktop = None
        if desktop_request:
            desktop, handoff = self._desktop_handoff(owner, body)
            sources = [desktop["source"]]
            if handoff is not None:
                # First handoff: continue exactly where the PC was paused, with
                # the PC's selected tracks unless the tablet chose its own.
                seconds = handoff["seconds"]
                audio = audio if audio is not None else handoff["audio"]
                subtitle = subtitle if subtitle is not None else handoff["subtitle"]
        if subtitle is None:
            subtitle = next((10001 + index for index, url in enumerate(sources[1:]) if url in selected_subtitles), None)
        title = desktop["title"] if desktop else str(body.get("title") or ("Tablet video" if "tabletSource" in body else "Jellyfin video"))[:512]
        with self.operation:
            with self.lock:
                previous = self.sessions.get(self.active)
            if previous and previous.owner != owner:
                raise ApiError(409, "pc_busy", "The PC is processing a session for another paired device")
            if previous:
                self._remove(previous, preserve_subtitles=previous.source_urls == sources, wait=False)
            session = Session(uuid.uuid4().hex, owner, title, profile, sources, audio, subtitle)
            session.desktop = desktop
            session.subtitle_names = subtitle_names
            session.subtitle_key = self._subtitle_key(owner, sources)
            with self.lock:
                self.sessions[session.id] = session
                self.active = session.id
            self._new_generation(session, seconds)
        deadline = time.monotonic() + self.config.startup_wait_seconds
        while time.monotonic() < deadline:
            status = self._worker_status(session.generation)
            if (status.get("durationSeconds") or 0) > 0 or status.get("state") in ("error", "complete", "stopped"):
                break
            time.sleep(0.05)
        return self.describe(session)

    def owned(self, identifier, owner):
        with self.lock:
            session = self.sessions.get(identifier)
            if session is None or session.owner != owner:
                raise ApiError(404, "session_not_found", "This playback session is unavailable")
            session.touched = time.monotonic()
            return session

    def _worker_status(self, generation):
        try:
            status = dict(generation.worker.status)
        except Exception:
            status = {"state": "starting"}
        if generation.forced_error:
            status.update(state="error", error=generation.forced_error)
        if "error" in status:
            status["error"] = scrub_error(status["error"])
        if generation.cache is not None:
            status["cacheBytesOnDisk"] = generation.cache.allocated_size()
            status["cacheAllocationIsPhysical"] = generation.cache.allocation_is_physical
            status["evictedBeforeBytes"] = generation.cache.evicted_before
            status["rollingCacheSupported"] = generation.cache.supported
            status["cacheHistoryBytes"] = generation.cache.retain_bytes
            status["cacheHeaderBytes"] = generation.cache.header_bytes
        with self.lock:
            subtitle_entry = self.subtitle_jobs.get(generation.subtitle_key)
            if subtitle_entry and subtitle_entry.job.state == "preparing":
                status["subtitlePreparationSeconds"] = round(time.monotonic() - subtitle_entry.job.created, 1)
        return status

    def describe(self, session):
        generation = session.generation
        status = self._worker_status(generation)
        source_tracks = []
        for stream in status.get("streams", []):
            kind = stream.get("codec_type")
            if kind not in ("audio", "subtitle"):
                continue
            tags, disposition = stream.get("tags", {}), stream.get("disposition", {})
            source_tracks.append({"index": stream["index"], "type": kind,
                                  "language": str(tags.get("language") or "und")[:40],
                                  "title": str(tags.get("title") or "")[:200],
                                  "codec": str(stream.get("codec_name") or "")[:40],
                                  "default": bool(disposition.get("default")),
                                  "forced": bool(disposition.get("forced"))})
        inline_subtitles = status.get("subtitleMode") == "inline"
        response = {
            "id": session.id, "generation": generation.id, "title": session.title,
            "profileId": session.profile["id"],
            "profileIds": session.profile.get("compositionIds", [session.profile["id"]]),
            "quality": session.profile.get("compositionQuality") or ("high" if session.profile.get("quality") == "high" else "exact" if session.profile.get("rgb") else "lossless-yuv"),
            "composition": {
                "stages": session.profile.get("compositionStages", []),
                "provenance": session.profile.get("compositionProvenance", []),
            },
            "streamUrl": f"{self.public_base()}/stream/{generation.id}/{generation.token}/media.mkv",
            "durationSeconds": status.get("durationSeconds"),
            "startSeconds": generation.start_seconds,
            "streamTimestampOriginSeconds": 0,
            "renderAheadSeconds": self.config.render_ahead_seconds,
            "playbackCacheSeconds": self.config.playback_cache_seconds,
            "sourceTracks": source_tracks,
            "audioStreamIndex": status.get("audioStreamIndex", session.audio_index),
            "subtitleStreamIndex": status.get("subtitleStreamIndex", session.subtitle_index),
            "subtitleMode": "inline" if inline_subtitles else "bundle",
            "width": status.get("width", 0), "height": status.get("height", 0),
            "videoFormat": status.get("videoFormat", session.profile.get("videoFormat", "matroska")),
            "state": status.get("state", "starting"),
            "processing": status,
            "processingPaused": bool(status.get("processingPaused", False)),
            "playbackPositionSeconds": session.playback_position,
            "playbackPaused": session.playback_paused,
            "clientBuffering": session.client_buffering,
            "playbackClockSource": "client reports only; worker progress is not playback position",
            # A separate subtitle-only MKV retains the complete source timeline,
            # active ASS/PGS state and fonts across video seeks. It must not be
            # interleaved into a video stream whose clock restarts at zero.
            "subtitleUrls": [f"{self.public_base()}/subtitle/{generation.id}/{generation.token}/tracks.mkv"]
                            if status.get("subtitleBundleReady") and not inline_subtitles else [],
            "subtitleState": status.get("subtitleState") or ("ready" if status.get("subtitleBundleReady") else "preparing" if status.get("subtitleBundleExpected") else "none"),
            "subtitleTimeBase": "stream" if inline_subtitles else "source",
            "subtitleDelaySeconds": 0 if inline_subtitles else -generation.start_seconds,
        }
        for key in ("tracks", "error"):
            if key in status:
                response[key] = status[key]
        desktop = getattr(session, "desktop", None)
        if desktop:
            # Opaque reference for re-creating this session (seek/track/preset).
            response["desktopSource"] = session.desktop["token"]
            titles = session.desktop.get("playlist") or []
            response["desktopPlaylist"] = {"index": session.desktop.get("playlistIndex", -1),
                                           "count": len(titles), "titles": titles}
        return response

    @staticmethod
    def _check_control_generation(session, expected):
        # A queued control request from the old player must never change a
        # replacement stream's clock or leave its producer paused.
        if expected is None:
            return
        if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{32}", expected):
            raise ApiError(400, "invalid_generation", "The playback generation is invalid")
        if not session.generation or session.generation.id != expected:
            raise ApiError(409, "stale_generation", "This control belongs to an earlier playback stream")

    def seek(self, identifier, owner, seconds, generation=None):
        seconds = numeric_seconds(seconds)
        with self.operation:
            session = self.owned(identifier, owner)
            self._check_control_generation(session, generation)
            duration = self._worker_status(session.generation).get("durationSeconds")
            if isinstance(duration, (float, int)) and duration > 0:
                seconds = min(seconds, max(0.0, duration - 0.05))
            self._stop_generation(session.generation, wait=False)
            session.processing_paused = False
            session.playback_position = seconds
            self._new_generation(session, seconds)
            return self.describe(session)

    def pause(self, identifier, owner, paused, generation=None):
        if not isinstance(paused, bool):
            raise ApiError(400, "invalid_pause", "paused must be true or false")
        with self.operation:
            session = self.owned(identifier, owner)
            self._check_control_generation(session, generation)
            if not getattr(session.generation.worker, "supports_client_buffering", False):
                session.generation.worker.pause(paused)
            session.playback_paused = paused
            self._update_flow(session)
            return self.describe(session)

    def progress(self, identifier, owner, body):
        position = numeric_seconds(body.get("positionSeconds"), "positionSeconds")
        with self.operation:
            session = self.owned(identifier, owner)
            self._check_control_generation(session, body.get("generation"))
            paused = body.get("paused", session.playback_paused)
            if not isinstance(paused, bool):
                raise ApiError(400, "invalid_pause", "paused must be true or false")
            buffering = body.get("clientBuffering", session.client_buffering)
            if not isinstance(buffering, bool):
                raise ApiError(400, "invalid_buffering", "clientBuffering must be true or false")
            session.playback_position, session.playback_paused = position, paused
            session.client_buffering = buffering
            self._update_flow(session)
            return self.describe(session)

    def _update_flow(self, session):
        generation = session.generation
        if not generation or generation.cancelled.is_set():
            return
        controller = getattr(generation.worker, "set_flow_control", None)
        if controller is not None:
            position = session.playback_position if session.playback_position is not None else generation.start_seconds
            if getattr(generation.worker, "supports_client_buffering", False):
                controller(position, session.playback_paused, session.client_buffering)
            else:
                controller(position, session.playback_paused)

    def _safe_cleanup(self, directory):
        candidate = Path(directory).resolve()
        if candidate == self.work_dir or not candidate.is_relative_to(self.work_dir):
            raise RuntimeError("Refusing to remove a path outside the session cache")
        try:
            shutil.rmtree(candidate)
        except FileNotFoundError:
            pass
        except OSError:
            self.retired.append(candidate)

    def _stop_generation(self, generation, wait=True):
        # Retiring a session used to erase the only evidence of a render stall.
        # Keep a bounded, credential-free final snapshot before deleting media.
        try:
            state = self._worker_status(generation)
            keys = ("state", "error", "errorStage", "startSeconds", "durationSeconds",
                    "width", "height", "encodedWidth", "encodedHeight", "outputFps",
                    "encodedFrames", "encodedSeconds", "bufferedSeconds", "processingPaused",
                    "processingPauseRequested", "processingPauseUnconfirmed", "ipcControlAvailable",
                    "recentEncodedFps", "recentOutputMbps", "playbackPaused", "clientBuffering",
                    "playbackPositionSeconds", "cacheBytesOnDisk", "bytesReady", "videoComplete",
                    "pacingMode", "pacingLimited", "renderAheadTargetSeconds", "producerFramesSent",
                    "flowControlAgeSeconds", "estimatedPlaybackPositionSeconds", "playbackBuffering",
                    "sourceMetadataReused", "probeStartedUnixSeconds", "probeReadyUnixSeconds",
                    "rawWidth", "rawHeight", "sourceWidth", "sourceHeight", "outputSizing")
            snapshot = {key: state[key] for key in keys if key in state}
            snapshot.update(generation=generation.id, retiredUnixSeconds=time.time(),
                            bytesServed=generation.bytes_served)
            history = Path(self.config.private_dir) / "playback-history"
            history.mkdir(parents=True, exist_ok=True)
            (history / (generation.id + ".json")).write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
            for old in sorted(history.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)[24:]:
                old.unlink()
        except (OSError, ValueError, TypeError):
            LOGGER.warning("Playback diagnostic snapshot could not be saved")
        generation.cancelled.set()
        with self.lock:
            self.generations.pop(generation.id, None)

        def finish():
            try:
                generation.worker.stop()
            except Exception:
                LOGGER.warning("Worker stop failed; the generation is revoked")
            self._safe_cleanup(generation.output_path.parent)

        if wait:
            finish()
        else:
            # Seeks and track/preset changes: the old generation is already
            # revoked (no stream, no source); let its processes wind down while
            # the replacement starts, instead of making every seek wait for it.
            threading.Thread(target=finish, name="bridge-retire-generation", daemon=True).start()

    def _remove(self, session, preserve_subtitles=False, wait=True):
        if session.generation:
            self._stop_generation(session.generation, wait)
        if not preserve_subtitles and session.subtitle_key:
            self._cancel_subtitle_job(session.subtitle_key)
        with self.lock:
            self.sessions.pop(session.id, None)
            if self.active == session.id:
                self.active = None

    def delete(self, identifier, owner):
        with self.operation:
            session = self.owned(identifier, owner)
            desktop, position = session.desktop, session.playback_position
            self._remove(session)
        if desktop and isinstance(position, (int, float)) and position > 0:
            # The tablet closed its player: leave desktop MPV paused where the
            # tablet stopped, if it still has the same video open.
            try:
                self.desktop.return_to(desktop["player"], desktop["path"], position, desktop.get("playlistIndex"))
            except Exception:
                LOGGER.warning("Desktop player position could not be restored")

    def generation(self, identifier, token, source=False):
        with self.lock:
            generation = self.generations.get(identifier)
            expected = generation.source_token if source and generation else generation.token if generation else ""
            if not generation or generation.cancelled.is_set() or (generation.source_only and not source) or not hmac.compare_digest(token, expected):
                raise ApiError(404, "stream_not_found", "This stream generation is unavailable")
            if not generation.source_only and self.active in self.sessions:
                self.sessions[self.active].touched = time.monotonic()
            return generation

    def _monitor(self):
        while not self.closed.wait(1.0):
            with self.lock:
                sessions = list(self.sessions.values())
            for session in sessions:
                generation = session.generation
                if not generation:
                    continue
                try:
                    # Demand pacing extrapolates only fresh client reports.
                    # Maintenance must not turn an old position into a new one.
                    if not getattr(generation.worker, "supports_client_buffering", False):
                        self._update_flow(session)
                    with generation.reader_lock:
                        consumed = min(generation.readers.values()) if generation.readers else None
                        generation.cache.reclaim(consumed)
                    subtitle_path = generation.output_path.with_name("subtitles.mkv")
                    size = generation.cache.allocated_size() + (subtitle_path.stat().st_size if subtitle_path.exists() else 0)
                    free = shutil.disk_usage(self.work_dir).free
                    if size > self.config.max_session_bytes or free < self.config.min_free_disk_bytes:
                        generation.forced_error = "The session cache reached its configured storage limit; increase the cache allowance or free disk space"
                        generation.cancelled.set()
                        generation.worker.stop()
                    # The tablet reports progress every few seconds, even while
                    # paused. Silence means its app closed or crashed: end the
                    # session so the PC stops showing "Now playing" and frees
                    # the GPU (the tablet re-creates it if it comes back).
                    if time.monotonic() - session.touched > min(self.config.session_idle_seconds, CLIENT_GONE_SECONDS):
                        with self.operation:
                            if self.sessions.get(session.id) is session:
                                self._remove(session)
                except OSError:
                    pass
                except Exception:
                    LOGGER.warning("Session maintenance failed")
            pending, self.retired = self.retired, []
            for directory in pending:
                self._safe_cleanup(directory)
            try:
                self._prune_subtitle_cache()
            except OSError:
                pass

    def close(self):
        self.closed.set()
        self.monitor.join(timeout=3)
        with self.operation:
            for session in list(self.sessions.values()):
                self._remove(session)
            with self.lock:
                entries = list(self.subtitle_jobs.values())
                self.subtitle_jobs.clear()
                for entry in entries:
                    entry.source_generation.cancelled.set()
                    self.generations.pop(entry.source_generation.id, None)
            for entry in entries:
                entry.job.stop()


class BridgeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"
    request_queue_size = 16

    def __init__(self, config, manager, pairing):
        self.config, self.manager, self.pairing = config, manager, pairing
        self.slots = threading.BoundedSemaphore(config.max_http_connections)
        super().__init__((config.listen_host, config.port), BridgeHandler)
        manager.port = self.server_port

    def server_bind(self):
        if os.name == "nt":
            # Windows SO_REUSEADDR permits a second process to share this port,
            # making requests reach either bridge. Reserve it before binding.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def server_close(self):
        self.manager.close()
        super().server_close()


class BridgeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "JellyfinUpscaleBridge/" + __version__
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(35)

    def log_message(self, fmt, *args):
        if self.server.config.access_log:
            # Never log raw paths, queries, credentials or stream capabilities.
            category = self.path.split("/", 2)[1] if self.path.startswith("/") else "invalid"
            LOGGER.info("HTTP %s /%s", self.command, category if category in ("api", "source", "stream", "subtitle") else "unknown")

    def _json(self, status, body):
        data = json.dumps(body, separators=(",", ":"), allow_nan=False).encode("utf-8")
        self._response_started = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _body(self):
        if self.headers.get("Transfer-Encoding"):
            raise ApiError(400, "invalid_body", "Use a fixed Content-Length for API requests")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ApiError(400, "invalid_body", "Content-Length is invalid") from None
        if not 0 <= length <= MAX_BODY:
            self.close_connection = True
            raise ApiError(413, "body_too_large", "The API request body is too large")
        try:
            value = json.loads(self.rfile.read(length)) if length else {}
        except (ValueError, UnicodeError):
            raise ApiError(400, "invalid_json", "The API request body must be valid JSON") from None
        if not isinstance(value, dict):
            raise ApiError(400, "invalid_json", "The API request body must be a JSON object")
        return value

    def _dispatch(self):
        parsed = urlsplit(self.path)
        if parsed.query:
            raise ApiError(400, "invalid_query", "Bridge API and capability URLs do not accept query parameters")
        path = parsed.path
        manager = self.server.manager
        if self.command in ("GET", "HEAD") and path == "/api/health":
            self._json(200, {"name": "Jellyfin Upscale Bridge", "version": __version__, "requiresPairing": True})
            return
        if self.command == "POST" and path == "/api/pair":
            body = self._body()
            token = self.server.pairing.pair(body.get("code"), body.get("deviceName"), self.client_address[0])
            self._json(200, {"token": token, "profiles": manager.profiles()})
            return
        match = re.fullmatch(r"/(stream|source|subtitle)/([a-f0-9]{32})/([A-Za-z0-9_-]{32,128})/(media\.mkv|tracks\.mkv|[0-9]+)", path)
        if self.command in ("GET", "HEAD") and match:
            kind, identifier, token, tail = match.groups()
            if kind == "source" and not ipaddress.ip_address(self.client_address[0]).is_loopback:
                raise ApiError(403, "loopback_only", "The worker source proxy is accessible only on the PC")
            generation = manager.generation(identifier, token, source=kind == "source")
            if kind == "stream":
                if tail != "media.mkv":
                    raise ApiError(404, "stream_not_found", "The requested stream is unavailable")
                self._stream(generation)
            elif kind == "subtitle" and tail == "tracks.mkv":
                self._subtitle_bundle(generation)
            else:
                if not tail.isdigit() or (kind == "subtitle" and int(tail) == 0):
                    raise ApiError(404, "source_not_found", "The requested source is unavailable")
                self._source(generation, int(tail))
            return
        owner = self.server.pairing.authenticate(self.headers.get("Authorization"))
        if self.command in ("GET", "HEAD") and path == "/api/lsfg/library":
            self._lsfg_library()
            return
        if self.command == "GET" and path == "/api/profiles":
            self._json(200, {"profiles": manager.profiles()})
            return
        if self.command == "POST" and path == "/api/sessions":
            self._json(200, manager.create(owner, self._body(), self.client_address[0]))
            return
        if self.command == "GET" and path == "/api/desktop/playback":
            self._json(200, manager.desktop_playback())
            return
        match = re.fullmatch(r"/api/sessions/([a-f0-9]{32})(?:/(seek|pause|progress))?", path)
        if match:
            identifier, action = match.groups()
            if self.command == "GET" and not action:
                self._json(200, manager.describe(manager.owned(identifier, owner)))
                return
            if self.command == "DELETE" and not action:
                manager.delete(identifier, owner)
                self._json(200, {"deleted": True})
                return
            if self.command == "POST" and action:
                body = self._body()
                result = manager.seek(identifier, owner, body.get("seconds"), body.get("generation")) if action == "seek" else manager.pause(identifier, owner, body.get("paused"), body.get("generation")) if action == "pause" else manager.progress(identifier, owner, body)
                self._json(200, result)
                return
        raise ApiError(404, "not_found", "The requested bridge endpoint does not exist")

    def _lsfg_library(self):
        """Provision the owner's installed LSFG shaders to their paired tablet.

        The DLL stays out of APKs and release assets. Read one open file so its
        advertised digest and streamed bytes belong to the same version.
        """
        try:
            library = OWNED_LSFG_LIBRARY.open("rb")
        except OSError:
            raise ApiError(404, "lsfg_library_missing", "The PC's installed Lossless.dll is unavailable") from None
        with library:
            size = os.fstat(library.fileno()).st_size
            if not 64 <= size <= MAX_LSFG_LIBRARY_BYTES or library.read(2) != b"MZ":
                raise ApiError(422, "lsfg_library_invalid", "The installed Lossless.dll is invalid or too large")
            library.seek(0)
            digest = hashlib.file_digest(library, "sha256").hexdigest()
            library.seek(0)
            self._response_started = True
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("X-Content-SHA256", digest)
            self.send_header("ETag", '"' + digest + '"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.close_connection = True
            self.end_headers()
            if self.command == "HEAD":
                return
            while chunk := library.read(256 * 1024):
                self.wfile.write(chunk)

    @contextmanager
    def _reader_guard(self, generation, start, end, complete):
        identifier = None
        with generation.reader_lock:
            if self.command != "HEAD":
                if generation.cache.overlaps_evicted(start, end + 1 if complete else None):
                    raise ApiError(410, "stream_cache_evicted", "Resume playback from the current position using the session seek API")
                identifier = uuid.uuid4().hex
                generation.readers[identifier] = start
        try:
            yield identifier
        finally:
            if identifier is not None:
                with generation.reader_lock:
                    generation.readers.pop(identifier, None)

    def _write_media(self, payload, generation):
        """Handle long tablet pauses without truncating a partially sent chunk.

        sendall() can time out after sending an unknown prefix. Keep the exact
        offset ourselves, retry socket backpressure, and check cancellation at
        least once a second so deleting a session still releases this handler.
        """
        pending = memoryview(payload)
        while pending:
            if generation.cancelled.is_set():
                raise ConnectionAbortedError("Playback generation was cancelled")
            try:
                sent = self.connection.send(pending)
            except socket.timeout:
                continue
            if sent == 0:
                raise ConnectionResetError("Playback connection closed")
            pending = pending[sent:]

    def _playback_paused(self, generation):
        manager = self.server.manager
        with manager.lock:
            session = manager.sessions.get(manager.active)
            return bool(session and session.generation is generation and session.playback_paused)

    def _subtitle_bundle(self, generation):
        path = generation.output_path.with_name("subtitles.mkv")
        deadline = time.monotonic() + self.server.config.stream_wait_seconds
        while not generation.cancelled.is_set() and time.monotonic() < deadline:
            state = self.server.manager._worker_status(generation)
            if state.get("subtitleBundleReady") and path.is_file():
                break
            if state.get("subtitleState") == "error":
                raise ApiError(502, "subtitles_unavailable", state.get("subtitleError") or "The PC could not prepare the subtitle tracks")
            if state.get("state") in ("error", "stopped", "complete"):
                raise ApiError(502, "subtitles_unavailable", "The PC could not prepare the subtitle tracks")
            time.sleep(.05)
        else:
            raise ApiError(504, "subtitles_not_ready", "The PC is still preparing subtitle tracks")
        size = path.stat().st_size
        start, end = 0, size - 1
        requested = self.headers.get("Range")
        if requested:
            match = re.fullmatch(r"bytes=([0-9]+)-([0-9]*)", requested)
            if not match:
                raise ApiError(416, "invalid_subtitle_range", "The subtitle range is invalid")
            start = int(match.group(1))
            end = min(end, int(match.group(2))) if match.group(2) else end
            if start > end:
                raise ApiError(416, "invalid_subtitle_range", "The subtitle range is unavailable")
        with path.open("rb") as media:
            self._response_started = True
            self.send_response(206 if requested else 200)
            self.send_header("Content-Type", "video/x-matroska")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.close_connection = True
            if requested:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            self.connection.settimeout(1)
            media.seek(start)
            remaining = end - start + 1
            while remaining and not generation.cancelled.is_set():
                chunk = media.read(min(256 * 1024, remaining))
                if not chunk:
                    raise ConnectionAbortedError("Subtitle bundle ended unexpectedly")
                self._write_media(chunk, generation)
                remaining -= len(chunk)

    def _stream(self, generation):
        path = generation.output_path
        deadline = time.monotonic() + self.server.config.stream_wait_seconds
        while not generation.cancelled.is_set() and time.monotonic() < deadline:
            if path.exists() and path.stat().st_size:
                break
            status = self.server.manager._worker_status(generation)
            if status.get("state") in ("error", "stopped", "complete"):
                raise ApiError(502, "worker_failed", status.get("error") or "The media worker produced no stream")
            time.sleep(0.05)
        else:
            if generation.cancelled.is_set():
                # A newer seek replaced this stream before it was opened.
                raise ApiError(410, "stream_replaced", "A newer seek replaced this stream")
            raise ApiError(504, "stream_not_ready", "The PC has not produced a playable stream yet")
        requested_range = self.headers.get("Range")
        status = self.server.manager._worker_status(generation)
        complete = bool(status.get("videoComplete")) or status.get("state") == "complete"
        start, end = 0, path.stat().st_size - 1
        if requested_range and requested_range != "bytes=0-":
            match = re.fullmatch(r"bytes=([0-9]+)-([0-9]*)", requested_range)
            if not match or not complete:
                raise ApiError(416, "use_session_seek", "Use the session seek API while the stream is being generated")
            start = int(match.group(1))
            end = min(end, int(match.group(2))) if match.group(2) else end
            if start > end:
                raise ApiError(416, "range_not_available", "The requested stream range is unavailable")
        with self._reader_guard(generation, start, end, complete) as reader_id, path.open("rb") as media:
            media.seek(start)
            self._response_started = True
            self.send_response(206 if requested_range and complete else 200)
            self.send_header("Content-Type", "video/x-matroska")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Accept-Ranges", "bytes" if complete and not generation.cache.evicted_before else "none")
            if complete:
                self.send_header("Content-Length", str(end - start + 1))
                if requested_range:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{path.stat().st_size}")
            else:
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            if self.command == "HEAD":
                return
            self.connection.settimeout(1)
            idle_deadline = time.monotonic() + self.server.config.stream_wait_seconds
            remaining = end - start + 1 if complete else None
            last_growth = time.monotonic()
            while not generation.cancelled.is_set():
                chunk = media.read(min(256 * 1024, remaining) if remaining is not None else 256 * 1024)
                if chunk:
                    if complete:
                        self._write_media(chunk, generation)
                        remaining -= len(chunk)
                        if remaining <= 0:
                            break
                    else:
                        self._write_media(f"{len(chunk):X}\r\n".encode("ascii") + chunk + b"\r\n", generation)
                    generation.bytes_served += len(chunk)
                    with generation.reader_lock:
                        generation.readers[reader_id] = media.tell()
                    with self.server.manager.lock:
                        if self.server.manager.active in self.server.manager.sessions:
                            self.server.manager.sessions[self.server.manager.active].touched = time.monotonic()
                    idle_deadline = time.monotonic() + self.server.config.stream_wait_seconds
                    last_growth = time.monotonic()
                    continue
                worker = self.server.manager._worker_status(generation)
                if worker.get("videoComplete") or worker.get("state") == "complete":
                    break
                if self._playback_paused(generation):
                    idle_deadline = time.monotonic() + self.server.config.stream_wait_seconds
                if worker.get("state") in ("error", "stopped") or time.monotonic() > idle_deadline:
                    self.close_connection = True
                    return
                if not complete and time.monotonic() - last_growth >= STREAM_KEEPALIVE_SECONDS:
                    # The muxers flush whole packets, so after seconds of no
                    # growth the file ends on an element boundary. Skip if a
                    # write started meanwhile; the next read picks it up.
                    if path.stat().st_size == media.tell():
                        self._write_media(f"{len(MATROSKA_VOID):X}\r\n".encode("ascii") + MATROSKA_VOID + b"\r\n", generation)
                    last_growth = time.monotonic()
                time.sleep(0.05)
            if not complete:
                self._write_media(b"0\r\n\r\n", generation)
            self.connection.settimeout(35)

    def _local_source(self, generation, index, path):
        """Serve a desktop-handoff file chosen by the engine, with byte ranges."""
        try:
            media = open(path, "rb")
        except OSError:
            raise ApiError(404, "source_not_found", "The desktop video file is no longer available") from None
        with media:
            stat = os.fstat(media.fileno())
            total = stat.st_size
            with generation.source_identity_lock:
                generation.source_identities[index] = source_identity(total, None, str(stat.st_mtime_ns))
            start, end = 0, total  # end exclusive
            requested_range = self.headers.get("Range")
            if requested_range:
                match = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", requested_range)
                if not match or not any(match.groups()):
                    raise ApiError(400, "invalid_range", "The source range is invalid")
                left, right = match.groups()
                if left:
                    start = int(left)
                    if right:
                        if int(right) < start:
                            raise ApiError(400, "invalid_range", "The source range is invalid")
                        end = min(total, int(right) + 1)
                else:
                    start = max(0, total - int(right))
                if start >= total:
                    raise ApiError(416, "source_range_unsatisfiable", "The requested range is past the end of the media")
            self._response_started = True
            self.send_response(206 if requested_range else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(end - start))
            if requested_range:
                self.send_header("Content-Range", f"bytes {start}-{end - 1}/{total}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.close_connection = True
            self.end_headers()
            if self.command == "HEAD":
                return
            # Same backpressure handling as network sources: the decoder can be
            # held for a long time by demand-paced rendering.
            self.connection.settimeout(1)
            media.seek(start)
            remaining = end - start
            while remaining and not generation.cancelled.is_set():
                chunk = media.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ConnectionAbortedError("The desktop video file shrank while streaming")
                self._write_media(chunk, generation)
                remaining -= len(chunk)
            self.connection.settimeout(35)

    def _source(self, generation, index):
        if index < 0 or index >= len(generation.source_urls):
            raise ApiError(404, "source_not_found", "The requested source is unavailable")
        source_url = generation.source_urls[index]
        if source_url.startswith(LOCAL_SOURCE_PREFIX):
            self._local_source(generation, index, source_url[len(LOCAL_SOURCE_PREFIX):])
            return
        desktop_stream = source_url.startswith(REMOTE_SOURCE_PREFIX)
        if desktop_stream:
            source_url = source_url[len(REMOTE_SOURCE_PREFIX):]
        elif source_url.startswith(TABLET_SOURCE_PREFIX):
            source_url = source_url[len(TABLET_SOURCE_PREFIX):]  # no redirects below
        headers = {"User-Agent": "JellyfinUpscaleBridge/" + __version__, "Accept-Encoding": "identity"}
        requested_range = self.headers.get("Range")
        requested_start = requested_end = suffix = None
        if requested_range:
            match = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", requested_range)
            if not match or not any(match.groups()):
                raise ApiError(400, "invalid_range", "The source range is invalid")
            left, right = match.groups()
            if left:
                requested_start = int(left)
                requested_end = int(right) if right else None
                if requested_end is not None and requested_end < requested_start:
                    raise ApiError(400, "invalid_range", "The source range is invalid")
            else:
                suffix = int(right)
                if suffix <= 0:
                    raise ApiError(400, "invalid_range", "The source range is invalid")
            headers["Range"] = requested_range
        request_bytes = getattr(self.server.config, "upstream_request_bytes", 8 * 1024**2)
        source_sizes = getattr(generation, "source_sizes", {})
        known_total = source_sizes.get(index)

        def range_headers(offset, end_exclusive=None):
            last = offset + request_bytes - 1
            if known_total is not None:
                last = min(last, known_total - 1)
            if end_exclusive is not None:
                last = min(last, end_exclusive - 1)
            return dict(headers, Range=f"bytes={offset}-{last}")

        # Bound individual source responses. An open-ended CDN response can
        # expire while the decoder is backpressured by demand-paced rendering.
        # Stitch validated segments into the original worker response instead.
        # Disable environment/system proxies and every redirect. This is the
        # only network source given to workers; manifests are rejected below.
        # A desktop MPV stream URL came from the owner's own player (CDN links
        # may redirect between nodes); Jellyfin sources never follow redirects.
        opener = build_opener(ProxyHandler({})) if desktop_stream else build_opener(ProxyHandler({}), NoRedirects())
        retries = 0
        recovery_checkpoint = 0
        forwarded, start, end = 0, 0, None

        def recover_wait(reason):
            nonlocal retries, recovery_checkpoint
            # Count failures without useful progress, not every reconnect for
            # the lifetime of a large movie. A source that repeatedly delivers
            # good data before closing must not fail on its sixth segment.
            # Require meaningful progress so tiny error bodies cannot keep an
            # otherwise dead transfer retrying indefinitely.
            if forwarded - recovery_checkpoint >= 64 * 1024:
                retries = 0
                recovery_checkpoint = forwarded
            if retries >= 5:
                LOGGER.warning("Source recovery exhausted: forwarded_bytes=%d expected_bytes=%s retries=%d reason=%s", forwarded, end - start if end is not None else "unknown", retries, reason)
                raise ApiError(502, "jellyfin_source_interrupted", "The Jellyfin source stopped before all requested bytes arrived")
            retries += 1
            LOGGER.warning("Source recovery: forwarded_bytes=%d expected_bytes=%s retry=%d reason=%s", forwarded, end - start if end is not None else "unknown", retries, reason)
            if generation.cancelled.wait(min(2.0, .2 * 2 ** (retries - 1))):
                raise ConnectionAbortedError("Source generation was cancelled")

        def open_source(request_headers):
            while not generation.cancelled.is_set():
                try:
                    request = Request(source_url, headers=request_headers, method=self.command)
                    response = opener.open(request, timeout=self.server.config.upstream_timeout_seconds)
                    # Opening an online title may take time. Once its headers
                    # arrive, a stalled body must recover before the small
                    # processed-frame reserve drains for thirty seconds.
                    read_timeout = getattr(self.server.config, "upstream_read_timeout_seconds", self.server.config.upstream_timeout_seconds)
                    raw = getattr(getattr(response, "fp", None), "raw", None)
                    source_socket = getattr(raw, "_sock", None)
                    if source_socket is not None:
                        source_socket.settimeout(read_timeout)
                    return response
                except HTTPError as error:
                    status = error.code
                    error.close()
                    if status not in (408, 429, 500, 502, 503, 504):
                        raise ApiError(502, "jellyfin_source_error", f"Jellyfin refused the media request (HTTP {status}); redirects are disabled") from None
                    reason = "HTTP" + str(status)
                except (URLError, OSError, HTTPException) as error:
                    reason = type(error).__name__
                recover_wait(reason)
            raise ConnectionAbortedError("Source generation was cancelled")

        if self.command == "GET" and known_total is None:
            # This Jellyfin/TorBox proxy emits a malformed 206 (no Content-Range,
            # false Content-Length) when a bounded request exceeds EOF. Learn
            # the size with two bytes before sending any fixed-size request.
            # The same proxy mishandles end=0 as an open-ended range.
            discovery = open_source(dict(headers, Range="bytes=0-1"))
            try:
                discovered_start, _, known_total, _ = self._source_extent(discovery, "bytes=0-1")
                if discovered_start != 0:
                    raise ApiError(502, "jellyfin_range_mismatch", "Jellyfin returned a different media range")
                if known_total is not None:
                    source_sizes[index] = known_total
            finally:
                discovery.close()
        if self.command == "GET" and suffix is None:
            if known_total is not None and (requested_start or 0) >= known_total:
                raise ApiError(416, "source_range_unsatisfiable", "The requested range is past the end of the media")
            headers = range_headers(requested_start or 0, requested_end + 1 if requested_end is not None else None)
        upstream = open_source(headers)
        try:
            start, response_end, total, response_remaining = self._source_extent(upstream, headers.get("Range"))
            if known_total is not None and total != known_total:
                raise ApiError(502, "jellyfin_source_changed", "The Jellyfin media size changed while opening the source")
            if requested_range and upstream.status != 206 and not (requested_start == 0 and requested_end is None):
                raise ApiError(502, "jellyfin_range_ignored", "Jellyfin did not honor the requested media range")
            ranged_response = bool(requested_range and upstream.status == 206)
            expected_start = max(0, total - suffix) if suffix is not None and total is not None else requested_start or 0
            if (suffix is not None and total is None) or start != expected_start:
                raise ApiError(502, "jellyfin_range_mismatch", "Jellyfin returned a different media range")
            # Some origins return only a segment even for an open-ended request.
            # Advertise and finish the original requested extent, not that segment.
            end = min(requested_end + 1, total) if requested_end is not None and total is not None else requested_end + 1 if requested_end is not None else total
            if end is None and upstream.status == 206:
                end = response_end
            if end is not None and (end < start or (response_end is not None and response_end > end)):
                raise ApiError(502, "jellyfin_range_mismatch", "Jellyfin returned bytes outside the requested media range")
            etag = upstream.headers.get("ETag")
            modified = upstream.headers.get("Last-Modified")
            with generation.source_identity_lock:
                generation.source_identities[index] = source_identity(total, etag, modified)
            content_type = upstream.headers.get("Content-Type", "application/octet-stream")

            def begin_response():
                if self._response_started:
                    return
                self._response_started = True
                self.send_response(206 if ranged_response else 200)
                self.send_header("Content-Type", content_type)
                if end is not None:
                    self.send_header("Content-Length", str(end - start))
                if ranged_response:
                    self.send_header("Content-Range", f"bytes {start}-{end - 1}/{total if total is not None else '*'}")
                self.send_header("Connection", "close")
                self.close_connection = True
                if upstream.headers.get("Accept-Ranges"):
                    self.send_header("Accept-Ranges", upstream.headers["Accept-Ranges"])
                self.send_header("Cache-Control", "no-store")
                self.end_headers()

            if self.command == "HEAD":
                begin_response()
                return
            self.connection.settimeout(1)
            received = 0
            prefix = bytearray()
            prefix_checked = False
            prefix_limit = min(4096, end - start) if end is not None else 4096

            def forward_chunk(chunk, final=False):
                nonlocal forwarded, prefix_checked
                if not prefix_checked:
                    prefix.extend(chunk)
                    if len(prefix) < prefix_limit and not final:
                        return
                    if start == 0 and prefix.lstrip().startswith((b"#EXTM3U", b"<MPD", b"<!DOCTYPE html", b"<html")):
                        raise ApiError(502, "manifest_not_supported", "The PC worker requires original media, not a playlist or login page")
                    chunk = bytes(prefix)
                    prefix.clear()
                    prefix_checked = True
                begin_response()
                if chunk:
                    self._write_media(chunk, generation)
                    forwarded += len(chunk)

            while not generation.cancelled.is_set():
                if end is not None and start + received >= end:
                    forward_chunk(b"", final=True)
                    break
                read_failed = False
                amount = min(256 * 1024, response_remaining) if response_remaining is not None else 256 * 1024
                if end is not None:
                    amount = min(amount, end - start - received)
                try:
                    # read(n) can wait for an entire large buffer from an online
                    # source. read1 forwards whatever the socket has available.
                    chunk = (getattr(upstream, "read1", None) or upstream.read)(amount) if amount else b""
                except IncompleteRead as error:
                    chunk, read_failed, reason = error.partial, True, type(error).__name__
                except (URLError, OSError, HTTPException) as error:
                    chunk, read_failed, reason = b"", True, type(error).__name__
                if chunk:
                    received += len(chunk)
                    # Do not catch downstream send failures as upstream failures:
                    # a partially sent chunk cannot safely be replayed.
                    forward_chunk(chunk)
                    if response_remaining is not None:
                        response_remaining -= len(chunk)
                    if not read_failed:
                        continue
                elif not read_failed and end is None:
                    forward_chunk(b"", final=True)
                    break
                if end is not None and start + received >= end:
                    forward_chunk(b"", final=True)
                    break
                segment_complete = not read_failed and response_remaining == 0
                upstream.close()
                if not segment_complete:
                    recover_wait(reason if read_failed else "short_response")
                # Prefix bytes held for manifest sniffing are already received,
                # even though they have not yet been forwarded to the worker.
                resume_headers = range_headers(start + received, end)
                if etag and not etag.startswith("W/"):
                    resume_headers["If-Range"] = etag
                elif modified:
                    resume_headers["If-Range"] = modified
                upstream = open_source(resume_headers)
                resumed_start, response_end, resumed_total, response_remaining = self._source_extent(upstream, resume_headers.get("Range"))
                if upstream.status != 206 or resumed_start != start + received:
                    raise ApiError(502, "jellyfin_range_mismatch", "Jellyfin could not resume the interrupted media range")
                if total is not None and resumed_total != total:
                    raise ApiError(502, "jellyfin_source_changed", "The Jellyfin media size changed while resuming")
                if (etag and upstream.headers.get("ETag") != etag) or (modified and upstream.headers.get("Last-Modified") != modified):
                    raise ApiError(502, "jellyfin_source_changed", "The Jellyfin media changed while resuming")
                if end is not None and response_end > end:
                    raise ApiError(502, "jellyfin_range_mismatch", "Jellyfin returned bytes outside the requested media range")
                if total is None and resumed_total is not None:
                    total = resumed_total
                    if end is None:
                        end = resumed_total
            else:
                raise ConnectionAbortedError("Source generation was cancelled")
            self.connection.settimeout(35)
        finally:
            upstream.close()

    @staticmethod
    def _source_extent(upstream, requested_range=None):
        """Validate a response before its bytes enter an original-media stream."""
        if upstream.status not in (200, 206):
            raise ApiError(502, "jellyfin_source_error", "Jellyfin returned an unsupported media response")
        content_type = upstream.headers.get("Content-Type", "application/octet-stream").lower()
        if any(value in content_type for value in ("mpegurl", "dash+xml", "text/html")):
            raise ApiError(502, "manifest_not_supported", "The PC worker requires the original Jellyfin media stream")
        if upstream.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise ApiError(502, "jellyfin_source_encoding", "Jellyfin returned compressed HTTP media that cannot be resumed safely")
        length = upstream.headers.get("Content-Length")
        if length is not None and not re.fullmatch(r"[0-9]+", length):
            raise ApiError(502, "jellyfin_source_length", "Jellyfin returned an invalid media length")
        length = int(length) if length is not None else None
        if upstream.status == 200:
            return 0, length, length, length
        match = re.fullmatch(r"bytes ([0-9]+)-([0-9]+)/(\*|[0-9]+)", upstream.headers.get("Content-Range", ""))
        if not match:
            raise ApiError(502, "jellyfin_range_mismatch", "Jellyfin returned an invalid media range")
        start, last = int(match[1]), int(match[2])
        total = None if match[3] == "*" else int(match[3])
        if total is None:
            # A bounded first segment is not the end of the original file.
            # Its full size is required to synthesize the worker response and
            # distinguish a complete transfer from silent truncation.
            raise ApiError(502, "jellyfin_source_length", "Jellyfin omitted the original media size from a partial response")
        if last < start or (total is not None and last >= total) or (length is not None and length != last - start + 1):
            raise ApiError(502, "jellyfin_range_mismatch", "Jellyfin returned an inconsistent media range")
        requested = re.fullmatch(r"bytes=([0-9]+)-([0-9]+)", requested_range or "")
        if requested and start == int(requested[1]):
            # Some media proxies honor the starting offset but return extra
            # trailing bytes. Consume only the requested prefix and close that
            # response; a valid tiny Matroska seek must not become HTTP 502.
            last = min(last, int(requested[2]))
        return start, last + 1, total, last - start + 1

    def _handle(self):
        self._response_started = False
        try:
            self._dispatch()
        except ApiError as error:
            if self.path.startswith("/source/"):
                LOGGER.warning("Source request rejected: code=%s status=%d", error.code, error.status)
            self.close_connection = True
            if not self._response_started:
                self._json(error.status, {"error": error.code, "message": error.message})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, socket.timeout) as error:
            kind = self.path.split("/", 2)[1] if self.path.startswith("/") else "unknown"
            LOGGER.warning("HTTP transport ended: kind=%s exception=%s", kind if kind in ("source", "stream", "subtitle", "api") else "unknown", type(error).__name__)
            self.close_connection = True
        except Exception:
            # Exception strings may contain subprocess URLs or upstream secrets.
            LOGGER.error("A bridge request failed; private request details were suppressed")
            self.close_connection = True
            try:
                if not self._response_started:
                    self._json(500, {"error": "internal_error", "message": "The bridge could not complete this request"})
            except OSError:
                pass

    do_GET = _handle
    do_HEAD = _handle
    do_POST = _handle
    do_DELETE = _handle


def create_server(config, worker_factory=None, profiles_provider=None, pairing=None):
    manager = SessionManager(config, worker_factory, profiles_provider)
    server = None
    try:
        server = BridgeHTTPServer(config, manager, pairing)
        if pairing is None:
            server.pairing = PairingAuthority(config)
        return server
    except BaseException:
        if server is not None:
            server.server_close()
        else:
            manager.close()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--write-default-config", type=Path, metavar="PATH")
    args = parser.parse_args()
    config = load_config(args.config)
    if args.write_default_config:
        write_config(args.write_default_config, config)
        print(f"Configuration written to {args.write_default_config.resolve()}")
        return 0
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    server = create_server(config)
    authority = server.pairing
    authority.on_code = lambda code: print(f"Tablet pairing code: {code}", flush=True)
    print(f"Tablet pairing code: {authority.current_code()}", flush=True)
    print(f"Jellyfin Upscale Bridge {__version__}: {server.manager.public_base()}", flush=True)
    print("One media worker at a time. Pairing/API tokens and source URLs are never written to access logs.", flush=True)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
