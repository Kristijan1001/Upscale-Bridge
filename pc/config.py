"""Configuration and explicit trusted Jellyfin origins for the local bridge."""

from dataclasses import asdict, dataclass, field, fields, replace
import ipaddress
import json
import math
from pathlib import Path
import socket
from urllib.parse import urlsplit


PC_DIR = Path(__file__).resolve().parent
MEDIA_ROOT = Path(r"C:\Library\General\Utilities\Programs\Media Programs\Media Player Video")
JELLYFIN_ROOT = Path(r"C:\Library\General\Utilities\Programs\Shoko\Jellyfin\Jellyfin Server")


def discover_lan_address():
    """Prefer ordinary RFC1918 LAN addresses over VPN/overlay interfaces."""
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    except OSError:
        addresses = set()
    candidates = []
    for value in addresses:
        address = ipaddress.ip_address(value)
        if address.is_private and not address.is_loopback and not address.is_link_local:
            rank = 0 if value.startswith("192.168.") else 1 if value.startswith("10.") else 2
            candidates.append((rank, value))
    return sorted(candidates)[0][1] if candidates else "127.0.0.1"


def discover_mpv_root():
    if (MEDIA_ROOT / "mpv.exe").exists():
        return str(MEDIA_ROOT)
    if MEDIA_ROOT.exists():
        # Deliberately bounded; do not traverse the general media library.
        for pattern in ("*/mpv.exe", "*/*/mpv.exe"):
            matches = sorted(MEDIA_ROOT.glob(pattern))
            if matches:
                return str(matches[0].parent)
    return str(MEDIA_ROOT)


def parse_origin(value):
    parsed = urlsplit(value)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("Expected an HTTP(S) server origin")
    if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
        raise ValueError("Server origins cannot include credentials, query or fragment")
    if parsed.path not in ("", "/") or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("Server origins cannot include a path or control characters")
    host = parsed.hostname.lower()
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    return parsed.scheme.lower(), host, port


@dataclass
class BridgeConfig:
    listen_host: str = "0.0.0.0"
    port: int = 8765
    public_base_url: str = ""
    jellyfin_base_url: str = "http://127.0.0.1:8096"
    allowed_jellyfin_origins: list = field(default_factory=list)
    ffmpeg_path: str = str(JELLYFIN_ROOT / "ffmpeg.exe")
    ffprobe_path: str = str(JELLYFIN_ROOT / "ffprobe.exe")
    mpv_root: str = field(default_factory=discover_mpv_root)
    work_dir: str = str(PC_DIR / ".private" / "sessions")
    private_dir: str = str(PC_DIR / ".private")
    pairing_code_seconds: int = 600
    pairing_attempts_per_minute: int = 10
    max_http_connections: int = 32
    startup_wait_seconds: float = 2.0
    stream_wait_seconds: float = 120.0
    upstream_timeout_seconds: float = 30.0
    upstream_read_timeout_seconds: float = 2.0
    upstream_request_bytes: int = 8 * 1024**2
    session_idle_seconds: float = 3600.0
    max_session_bytes: int = 64 * 1024**3
    cache_header_bytes: int = 16 * 1024**2
    cache_retain_bytes: int = 64 * 1024**2
    render_ahead_seconds: float = 16.0
    playback_cache_seconds: float = 160.0
    paused_buffer_seconds: float = 2.0
    flow_extrapolation_seconds: float = 10.0
    rgb_transport: str = "planes"
    min_free_disk_bytes: int = 2 * 1024**3
    access_log: bool = False
    extra: dict = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.port, int) or not 0 <= self.port <= 65535:
            raise ValueError("Bridge port is invalid")
        if self.max_http_connections < 4 or self.pairing_attempts_per_minute < 1:
            raise ValueError("Connection and pairing limits must be positive")
        if self.pairing_code_seconds < 30 or self.stream_wait_seconds <= 0:
            raise ValueError("Pairing and stream timeouts are invalid")
        if not 0 < self.upstream_read_timeout_seconds <= self.upstream_timeout_seconds:
            raise ValueError("Source read timeout must be positive and no longer than the connection timeout")
        if not isinstance(self.upstream_request_bytes, int) or isinstance(self.upstream_request_bytes, bool) or not 64 * 1024 <= self.upstream_request_bytes <= 64 * 1024**2:
            raise ValueError("Source request size must be between 64 KiB and 64 MiB")
        if self.session_idle_seconds <= 0 or self.max_session_bytes < 1 or self.min_free_disk_bytes < 0:
            raise ValueError("Session storage limits are invalid")
        if not isinstance(self.cache_header_bytes, int) or isinstance(self.cache_header_bytes, bool) or self.cache_header_bytes < 0:
            raise ValueError("Cache header size must be a non-negative integer")
        if not isinstance(self.cache_retain_bytes, int) or isinstance(self.cache_retain_bytes, bool) or not 0 <= self.cache_retain_bytes <= 4096 * 1024**2:
            raise ValueError("cache_retain_bytes must be between 0 and 4096 MiB")
        for name, minimum, maximum in (("render_ahead_seconds", .25, 120),
                                       ("playback_cache_seconds", 5, 600),
                                       ("paused_buffer_seconds", 0, self.render_ahead_seconds),
                                       ("flow_extrapolation_seconds", 0, 30)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not minimum <= value <= maximum:
                raise ValueError(f"{name} must be between {minimum} and {maximum}")
        if self.rgb_transport not in {"planes", "atlas", "ffv1"}:
            raise ValueError("RGB transport must be planes, atlas or ffv1")
        scheme, host, _ = parse_origin(self.jellyfin_base_url)
        # Pin the upstream to a literal address. Incoming aliases are rewritten
        # to this fixed origin, so DNS changes cannot redirect a worker request.
        if host == "localhost":
            self.jellyfin_base_url = self.jellyfin_base_url.replace("localhost", "127.0.0.1")
        else:
            address = ipaddress.ip_address(host)
            if not (address.is_loopback or address.is_private):
                raise ValueError("The Jellyfin upstream must be a local/private literal IP address")
        if scheme != "http":
            raise ValueError("Use the local Jellyfin HTTP listener for the pinned PC upstream")
        if self.public_base_url:
            parse_origin(self.public_base_url)
            self.public_base_url = self.public_base_url.rstrip("/")
        if not self.allowed_jellyfin_origins:
            lan = discover_lan_address()
            self.allowed_jellyfin_origins = list(dict.fromkeys([
                self.jellyfin_base_url.rstrip("/"), "http://localhost:8096",
                "http://127.0.0.1:8096", "http://[::1]:8096", f"http://{lan}:8096",
                f"http://{socket.gethostname().lower()}:8096",
            ]))
        for origin in self.allowed_jellyfin_origins:
            parse_origin(origin)
        self.private_dir = str(Path(self.private_dir).expanduser().resolve())
        self.work_dir = str(Path(self.work_dir).expanduser().resolve())

    def worker_config(self):
        result = asdict(self)
        result.update(result.pop("extra", {}))
        return result


def load_config(path=None):
    candidate = Path(path) if path else PC_DIR / "bridge-config.json"
    if not candidate.exists():
        if path:
            raise FileNotFoundError(f"Configuration file does not exist: {candidate}")
        config = BridgeConfig()
        config._loaded_from = candidate.resolve()
        return config
    data = json.loads(candidate.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Configuration must be a JSON object")
    known = {item.name for item in fields(BridgeConfig)}
    extra = dict(data.get("extra", {}))
    extra.update({key: value for key, value in data.items() if key not in known})
    values = {key: value for key, value in data.items() if key in known and key != "extra"}
    config = BridgeConfig(**values, extra=extra)
    config._loaded_from = candidate.resolve()
    return config


def save_buffer_settings(config, render_seconds, playback_seconds, processed_cache_mib=None):
    """Validate and persist before applying live settings to this engine."""
    retain_bytes = config.cache_retain_bytes
    if processed_cache_mib is not None:
        if isinstance(processed_cache_mib, bool) or not isinstance(processed_cache_mib, (int, float)) or not math.isfinite(processed_cache_mib) or not 0 <= processed_cache_mib <= 4096:
            raise ValueError("Processed video history must be between 0 and 4096 MiB")
        retain_bytes = round(processed_cache_mib * 1024**2)
    extra = {key: value for key, value in config.extra.items()
             if key not in ("render_ahead_seconds", "playback_cache_seconds", "cache_retain_bytes")}
    updated = replace(config, render_ahead_seconds=render_seconds,
                      playback_cache_seconds=playback_seconds, cache_retain_bytes=retain_bytes, extra=extra)
    write_config(getattr(config, "_loaded_from", PC_DIR / "bridge-config.json"), updated)
    config.render_ahead_seconds = updated.render_ahead_seconds
    config.playback_cache_seconds = updated.playback_cache_seconds
    config.cache_retain_bytes = updated.cache_retain_bytes
    config.extra = updated.extra


def write_config(path, config):
    candidate = Path(path).resolve()
    candidate.parent.mkdir(parents=True, exist_ok=True)
    temporary = candidate.with_name(candidate.name + ".partial")
    try:
        temporary.write_text(json.dumps(asdict(config), indent=2) + "\n", encoding="utf-8")
        temporary.replace(candidate)
    finally:
        temporary.unlink(missing_ok=True)
