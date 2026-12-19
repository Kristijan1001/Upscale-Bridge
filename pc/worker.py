"""Local sequential media worker: mpv → existing VS/ONNX → libplacebo → MKV.

The external service owns authentication, URL validation, source proxies,
generation lifetimes and disk quotas. This module never contacts Jellyfin's
original authenticated URL: all readers use the same service-owned proxy URL.
"""
from __future__ import annotations

from collections import deque
from fractions import Fraction
import json
import hashlib
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import uuid

try:
    from .profiles import prepare_profile, resolve_profile, setting
    from .rgb_atlas import filter_graph as atlas_filter_graph
    from .rgb_planes import filter_graph as planes_filter_graph
    from .remux import timestamp_options
    from .rgb_atlas import gpu_filter as atlas_gpu_filter
    from .rgb_atlas import attach_chroma as atlas_attach_chroma
    from .nvidia_vpp import export_command as nvidia_export_command
    from .subtitles import prepare_subtitle_bundle
except ImportError:
    from profiles import prepare_profile, resolve_profile, setting
    from rgb_atlas import filter_graph as atlas_filter_graph
    from rgb_planes import filter_graph as planes_filter_graph
    from remux import timestamp_options
    from rgb_atlas import gpu_filter as atlas_gpu_filter
    from rgb_atlas import attach_chroma as atlas_attach_chroma
    from nvidia_vpp import export_command as nvidia_export_command
    from subtitles import prepare_subtitle_bundle


_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
GPU_ATLAS_VALIDATED = False
# jub_lsfg_pipe exit code when its consumer (the encoder) closed the stream.
LSFG_PIPE_OUTPUT_CLOSED = 5


def lsfg_pipe_executable(config):
    """The streaming after-shaders LSFG stage, or None to use VapourSynth."""
    configured = setting(config, "lsfg_pipe_path", None)
    path = Path(configured) if configured else Path(__file__).with_name("native") / "jub_lsfg_pipe.exe"
    return path if os.name == "nt" and path.is_file() else None


def _clean(text, sources=()):
    for source in sources:
        if source:
            text = text.replace(str(source), "<source>")
    text = re.sub(r"(?i)(api[_-]?key|token|authorization|password)([=:\s]+)[^\s&\"']+", r"\1\2<redacted>", text)
    return text


def probe_source(config, source_url, timeout=45, *, spawn=None, stop_event=None) -> dict:
    command = [str(setting(config, "ffprobe_path")), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(source_url)]
    if spawn is None:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=_HIDDEN)
    else:
        # Profile changes cancel this initial reader too. Leaving an untracked
        # remote probe alive made replacement wait on the former source read.
        process = spawn(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        deadline = time.monotonic() + timeout
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    raise InterruptedError("Source probing was cancelled")
                try:
                    output, errors = process.communicate(timeout=.1)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() > deadline:
                        raise TimeoutError("Source probing timed out")
            result = subprocess.CompletedProcess(command, process.returncode, output.decode("utf-8", "replace"), errors.decode("utf-8", "replace"))
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
            process.stdout.close()
            process.stderr.close()
    if result.returncode:
        raise RuntimeError("Source probe failed: " + _clean(result.stderr[-1500:], [source_url]))
    parsed = json.loads(result.stdout)
    streams = parsed.get("streams", [])
    videos = [row for row in streams if row.get("codec_type") == "video" and not row.get("disposition", {}).get("attached_pic")]
    if not videos:
        raise ValueError("Source has no video track")
    video = videos[0]
    transfer = video.get("color_transfer", "unknown")
    primaries = video.get("color_primaries", "unknown")
    if transfer in {"smpte2084", "arib-std-b67"} or primaries == "bt2020" or any("dovi" in str(row).lower() for row in video.get("side_data_list", [])):
        raise ValueError("This preset supports SDR BT.709. HDR/BT.2020/Dolby Vision needs a separate color-managed preset.")
    def rate(value):
        try:
            return Fraction(value) if value and value != "0/0" else Fraction(0)
        except (ValueError, ZeroDivisionError):
            return Fraction(0)
    fps = rate(video.get("avg_frame_rate")) or rate(video.get("r_frame_rate"))
    nominal = rate(video.get("r_frame_rate"))
    if fps <= 0 or fps > 240:
        raise ValueError("Source frame rate is unavailable or unsupported")
    # The sequential raw pipe has no per-frame timestamps. Never silently alter
    # a known variable-rate source's duration or its audio/subtitle sync.
    if nominal and abs(float(nominal / fps) - 1) > 0.015:
        raise ValueError("Variable frame-rate source requires the timestamp-preserving pipeline")
    width, height = int(video["width"]), int(video["height"])
    if width % 2 or height % 2:
        raise ValueError("Source has odd dimensions; this preset requires even dimensions")
    sar = rate(video.get("sample_aspect_ratio", "1:1").replace(":", "/")) or Fraction(1)
    format_info = parsed.get("format", {})
    try:
        source_start = float(format_info.get("start_time") or 0)
    except (TypeError, ValueError):
        source_start = 0.0
    if not math.isfinite(source_start):
        source_start = 0.0
    matroska = any(name in {"matroska", "webm"} for name in format_info.get("format_name", "").split(","))
    def duration_of(row):
        value = row.get("duration")
        if value is not None:
            try:
                duration = float(value)
                stream_start = float(row.get("start_time") or source_start)
                return max(0.0, duration + stream_start - source_start)
            except (ValueError, TypeError):
                pass
        value = row.get("tags", {}).get("DURATION")
        if value:
            try:
                hours, minutes, seconds = value.split(":")
                duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
                # Matroska DURATION tags contain the final timestamp, including
                # a nonzero container start, rather than elapsed duration.
                return max(0.0, duration - source_start) if matroska else duration
            except (ValueError, TypeError):
                pass
        return 0.0
    # Some subtitle tracks extend beyond the actual movie (the test fixture's
    # ASS track is 12s while its video/audio are 6s). Report the A/V timeline.
    durations = [duration_of(row) for row in streams if row.get("codec_type") in {"video", "audio"}]
    fallback = float(format_info.get("duration") or 0)
    if matroska:
        fallback = max(0.0, fallback - source_start)
    duration = max(durations, default=0) or fallback
    return {"width": width, "height": height, "fps": str(fps), "fpsFloat": float(fps), "sar": str(sar), "durationSeconds": duration, "sourceStartSeconds": source_start, "streams": streams, "video": video}


def _processed_dimensions(width, height, *, rgb_atlas=False, rgb_planes=False, hardware=True):
    """Keep the recipe's actual raster; never fit it to the tablet display."""
    width, height = int(width), int(height)
    if width < 2 or height < 2 or width % 2 or height % 2:
        raise ValueError(f"Processed output {width}x{height} requires positive even dimensions; it cannot be silently resized")
    encoded_width = width * 2 if rgb_atlas else width
    encoded_height = height * 2 if rgb_atlas and not rgb_planes else height
    # NVENC's HEVC 8K envelope. A client's narrower codec capability is checked
    # separately by the tablet; an RGB carrier can exceed this before RGB does.
    if hardware and (encoded_width > 8192 or encoded_height > 8192):
        raise ValueError(f"Full processed output {width}x{height} requires an encoded {encoded_width}x{encoded_height} frame, exceeding the HEVC hardware limit of 8192x8192. Choose a smaller processing recipe or direct high-quality HEVC; output was not downscaled")
    result = {"width": width, "height": height, "encodedWidth": encoded_width,
              "encodedHeight": encoded_height, "outputSizing": "processed"}
    if rgb_planes:
        result["rgbPlaneLayout"] = {"version": 2, "sampleBits": 10, "Y": ["R", "G"], "U": "B upper half", "V": "B lower half", "logicalWidth": width, "logicalHeight": height}
    elif rgb_atlas:
        result["atlasLayout"] = {"version": 1, "tiles": [["R", "G"], ["B", "zero"]], "sampleBits": 10, "rawPlane": "LUMA", "logicalWidth": width, "logicalHeight": height}
    return result


def _filter_path(path):
    # libavfilter option parsing has its own colon/backslash escaping layer.
    return str(Path(path).resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def _select_source_stream(streams, codec_type, requested):
    """Resolve one absolute source index; None uses source disposition/order."""
    candidates = [row for row in streams if row.get("codec_type") == codec_type]
    if requested is not None:
        if isinstance(requested, bool) or not isinstance(requested, int) or requested < -1:
            raise ValueError(f"Requested {codec_type} stream index must be an integer at least -1")
        if requested == -1:
            return None
        for row in candidates:
            if row.get("index") == requested:
                return row
        raise ValueError(f"Requested {codec_type} stream index {requested} is not present in the source")
    return next((row for row in candidates if row.get("disposition", {}).get("default") == 1),
                candidates[0] if candidates else None)


def _first_cluster_offset(path, size):
    """Inspect only top-level EBML headers; never scan media/font payloads."""
    with path.open("rb") as media:
        def vint(identifier=False):
            first = media.read(1)
            if not first or not first[0]:
                return None
            length = 1
            while not first[0] & (1 << (8 - length)):
                length += 1
            if identifier and length > 4:
                return None
            tail = media.read(length - 1)
            if len(tail) != length - 1:
                return None
            value = int.from_bytes(first + tail, "big")
            if not identifier:
                value &= (1 << (7 * length)) - 1
                if value == (1 << (7 * length)) - 1:
                    return -1  # unknown-sized Segment/Cluster
            return value

        if vint(True) != 0x1A45DFA3:
            return None
        header_size = vint()
        if header_size is None or header_size < 0:
            return None
        media.seek(header_size, 1)
        if vint(True) != 0x18538067 or vint() is None:
            return None
        for _ in range(64):
            offset = media.tell()
            element, length = vint(True), vint()
            if element is None or length is None:
                return None
            if element == 0x1F43B675:
                return offset
            if length < 0 or media.tell() + length > size:
                return None
            media.seek(length, 1)
    return None


def video_encoder_options(config, profile):
    """Select explicit ten-bit delivery encoding without altering processing.

    High quality uses bounded VBR after the existing GPU YUV420 conversion.
    Strict RGB/YUV options retain their original mathematically lossless mode.
    """
    rgb = bool(profile["rgb"])
    atlas = rgb and profile.get("rgbTransport", "atlas") in {"atlas", "planes"}
    if profile.get("quality") == "high":
        if rgb:
            raise ValueError("High quality HEVC requires the direct YUV420 transport")
        cq = setting(config, "stream_cq", 16)
        maxrate = setting(config, "stream_maxrate_mbps", 100)
        for name, value, minimum, maximum in (("stream_cq", cq, 0, 51), ("stream_maxrate_mbps", maxrate, 10, 300)):
            if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
                raise ValueError(f"{name} must be an integer from {minimum} to {maximum}")
        return ["-c:v", "hevc_nvenc", "-preset", "p3", "-tune", "hq", "-rc", "vbr", "-cq", str(cq), "-b:v", "0", "-maxrate", f"{maxrate}M", "-bufsize", f"{maxrate * 2}M", "-profile:v", "main10", "-pix_fmt", "p010le", "-g", "48", "-bf", "0", "-color_range", "tv", "-colorspace", "bt709"]
    if rgb and not atlas:
        return ["-c:v", "ffv1", "-level", "3", "-coder", "1", "-context", "1", "-g", "1", "-slices", "16", "-slicecrc", "1", "-pix_fmt", "gbrp10le", "-color_range", "pc", "-colorspace", "0"]
    preset = setting(config, "atlas_nvenc_preset", "p1") if atlas else "p4"
    if preset not in {"p1", "p2", "p3", "p4", "p5", "p6", "p7"}:
        raise ValueError("Invalid NVENC preset")
    return ["-c:v", "hevc_nvenc", "-preset", preset, "-tune", "lossless", "-rc", "constqp", "-qp", "0", "-profile:v", "main10", "-pix_fmt", "p010le", "-g", "24", "-bf", "0", "-color_range", "pc" if atlas else "tv", "-colorspace", "bt709"]


class Worker:
    supports_client_buffering = True

    def __init__(self, config, profile, source_url, output_path, start_seconds=0, audio_stream_index=None, subtitle_stream_index=None, subtitle_urls=None, on_update=None):
        self.config = config
        self.profile = resolve_profile(config, profile)
        self._rgb_planes = self.profile["rgb"] and self.profile.get("rgbTransport") == "planes"
        self._rgb_atlas = self.profile["rgb"] and self.profile.get("rgbTransport", "atlas") in {"atlas", "planes"}
        self._video_encoder_options = video_encoder_options(config, self.profile)
        if self._rgb_atlas and setting(config, "atlas_gpu_pack", False) and not GPU_ATLAS_VALIDATED:
            raise ValueError("Experimental GPU atlas packing is disabled: native-resolution lossless verification failed. Use the production CPU atlas packer.")
        self.source_url = str(source_url)
        self.output_path = Path(output_path).resolve()
        self.start_seconds = max(0.0, float(start_seconds))
        self.audio_stream_index = audio_stream_index
        self.subtitle_stream_index = subtitle_stream_index
        self.subtitle_urls = subtitle_urls or []
        self.on_update = on_update
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._processes = []
        self._logs = deque(maxlen=120)
        self._thread = None
        self._subtitle_thread = None
        self._diagnostic_time = 0.0
        self._diagnostic_stage = None
        self._diagnostic_rate_sample = None
        self._encoding_started = None
        self._ipc_pipe = r"\\.\pipe\jub-media-" + uuid.uuid4().hex
        self._flow_position = self.start_seconds
        self._flow_updated_at = time.monotonic()
        self._has_flow_control = False
        self._playback_paused = False
        self._playback_buffering = False
        self._flow_event = threading.Event()
        self._pump_thread = None
        self._pump_error = None
        self._pacing_update_at = 0.0
        self._state = {"state": "created", "durationSeconds": 0, "width": 0, "height": 0, "videoFormat": self.profile["videoFormat"], "error": None, "bytesReady": 0, "startSeconds": self.start_seconds, "encodedSeconds": 0, "encodedFrames": 0, "fps": 0, "speed": None, "pauseSupported": os.name == "nt", "processingPaused": False, "bufferedSeconds": 0, "subtitleBundleExpected": False, "subtitleBundleReady": False, "subtitleState": "none", "videoComplete": False}
        # Publish the clock before probing: the initial API response can arrive
        # while source metadata is still loading. Inline cues use stream PTS.
        self._state.update(subtitleMode="inline", subtitleTimeBase="stream", subtitleDelaySeconds=0,
                           audioStreamIndex=self.audio_stream_index,
                           subtitleStreamIndex=self.subtitle_stream_index)
        high, low, paused_high, paused_low = self._buffer_targets()
        self._state.update(renderAheadTargetSeconds=high, renderResumeTargetSeconds=low,
                           pausedRenderAheadTargetSeconds=paused_high, pausedRenderResumeTargetSeconds=paused_low,
                           activeRenderTargetSeconds=high, activeRenderResumeSeconds=low,
                           pacingMode="frame-demand", producerFramesSent=0, playbackBuffering=False)

    def _buffer_targets(self):
        high = float(setting(self.config, "render_ahead_seconds", 16))
        paused_high = float(setting(self.config, "paused_buffer_seconds", 2))
        if not math.isfinite(high) or not .25 <= high <= 120:
            raise ValueError("render_ahead_seconds must be between 0.25 and 120 for continuous frame pacing")
        if not math.isfinite(paused_high) or not 0 <= paused_high <= high:
            raise ValueError("paused_buffer_seconds must be between zero and render_ahead_seconds")
        horizon = float(setting(self.config, "flow_extrapolation_seconds", 10))
        if not math.isfinite(horizon) or not 0 <= horizon <= 30:
            raise ValueError("flow_extrapolation_seconds must be between zero and 30")
        # There is no pause/resume hysteresis: each frame gets its own deadline.
        return high, high, paused_high, paused_high

    def set_render_reserve(self, seconds):
        """Change the next-frame deadline without replacing the current stream."""
        paused = float(setting(self.config, "paused_buffer_seconds", 2))
        if (isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or
                not math.isfinite(seconds) or not max(.25, paused) <= seconds <= 120):
            raise ValueError(f"Rolling reserve must be between {max(.25, paused):g} and 120 seconds")
        with self._lock:
            if isinstance(self.config, dict):
                self.config["render_ahead_seconds"] = float(seconds)
            else:
                self.config.render_ahead_seconds = float(seconds)
            high, low, paused_high, paused_low = self._buffer_targets()
            active_high, active_low = (paused_high, paused_low) if self._playback_paused else (high, low)
        self._update(renderAheadTargetSeconds=high, renderResumeTargetSeconds=low,
                     pausedRenderAheadTargetSeconds=paused_high, pausedRenderResumeTargetSeconds=paused_low,
                     activeRenderTargetSeconds=active_high, activeRenderResumeSeconds=active_low)
        self._flow_event.set()

    @property
    def status(self):
        with self._lock:
            result = dict(self._state)
        try:
            result["bytesReady"] = self.output_path.stat().st_size
        except FileNotFoundError:
            pass
        return result

    def _update(self, **values):
        with self._lock:
            self._state.update(values)
            self._write_diagnostics()
        if self.on_update:
            try:
                self.on_update(self.status)
            except Exception:
                pass

    def _write_diagnostics(self):
        """Keep a small local snapshot without source URLs or process commands.

        The caller holds _lock, serializing the two producer threads and the
        atomic replace. Stage changes bypass the one-second progress throttle.
        """
        if self._thread is None:
            return
        now = time.monotonic()
        stage = tuple(self._state.get(key) for key in ("state", "subtitleState", "videoComplete", "processingPaused", "processingPauseRequested", "activeRenderTargetSeconds"))
        if stage == self._diagnostic_stage and now - self._diagnostic_time < 1:
            return
        timestamp = time.time()
        # Publish the actual sample time through status too; a GET must not
        # make an old producer-rate sample look current to the tablet.
        self._state["updatedUnixSeconds"] = timestamp
        try:
            size = self.output_path.stat().st_size
            if size:
                self._state.setdefault("firstBytesUnixSeconds", timestamp)
                if "firstClusterUnixSeconds" not in self._state:
                    cluster = _first_cluster_offset(self.output_path, size)
                    if cluster is not None:
                        self._state.update(firstClusterUnixSeconds=timestamp, firstClusterOffsetBytes=cluster)
        except OSError:
            size = 0
        frames = self._state["encodedFrames"]
        sample = self._diagnostic_rate_sample
        if sample is not None and now - sample[0] >= .1:
            seconds = now - sample[0]
            fps_now = max(0, frames - sample[1]) / seconds
            mbps_now = max(0, size - sample[2]) * 8 / seconds / 1_000_000
            # Frames leave the render pipeline in bursts, so half-second slices
            # swung 30-70 fps around a steady ~50. Report a ~4 s moving average.
            weight = 1 - math.exp(-seconds / 4.0)
            fps_old, mbps_old = self._state.get("recentEncodedFps"), self._state.get("recentOutputMbps")
            fps = fps_now if fps_old is None else fps_old + (fps_now - fps_old) * weight
            mbps = mbps_now if mbps_old is None else mbps_old + (mbps_now - mbps_old) * weight
            self._state.update(recentEncodedFps=round(fps, 3), recentOutputMbps=round(mbps, 3),
                               outputRateWindowSeconds=4.0)
        keys = ("state", "errorStage", "startSeconds", "durationSeconds", "width", "height", "encodedWidth", "encodedHeight", "rawWidth", "rawHeight", "sourceWidth", "sourceHeight", "outputSizing", "videoFormat", "sourceFps", "outputFps", "encodedFrames", "encodedSeconds", "fps", "speed", "bufferedSeconds", "renderAheadTargetSeconds", "renderResumeTargetSeconds", "pausedRenderAheadTargetSeconds", "pausedRenderResumeTargetSeconds", "activeRenderTargetSeconds", "activeRenderResumeSeconds", "recentEncodedFps", "recentOutputMbps", "outputRateWindowSeconds", "processingPaused", "processingPauseRequested", "pacingMode", "pacingLimited", "producerFramesSent", "flowControlAgeSeconds", "estimatedPlaybackPositionSeconds", "playbackBuffering", "subtitleMode", "subtitleTimeBase", "subtitleDelaySeconds", "audioStreamIndex", "subtitleStreamIndex", "subtitleState", "subtitleBundleExpected", "subtitleBundleReady", "videoComplete", "probeStartedUnixSeconds", "probeReadyUnixSeconds", "sourceMetadataReused", "decoderStartedUnixSeconds", "encoderStartedUnixSeconds", "firstBytesUnixSeconds", "firstClusterUnixSeconds", "firstClusterOffsetBytes", "firstEncodedFrameUnixSeconds")
        snapshot = {key: self._state[key] for key in keys if key in self._state}
        if "muxMode" in self._state:
            snapshot["muxMode"] = self._state["muxMode"]
        snapshot.update(updatedUnixSeconds=timestamp, playbackPositionSeconds=self._flow_position, playbackPaused=self._playback_paused)
        if self._encoding_started is not None:
            snapshot["encodingWallSeconds"] = round(now - self._encoding_started, 3)
        temporary = self.output_path.with_name("worker-status.partial.json")
        try:
            snapshot["bytesReady"] = size
            temporary.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
            temporary.replace(self.output_path.with_name("worker-status.json"))
        except OSError:
            return
        self._diagnostic_time, self._diagnostic_stage = now, stage
        if sample is None or now - sample[0] >= .1:
            self._diagnostic_rate_sample = (now, frames, size)

    def start(self):
        if self._thread is not None:
            raise RuntimeError("Worker already started")
        self._update(state="starting")
        self._thread = threading.Thread(target=self._run, name="media-worker", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        with self._lock:
            self._stop.set()
            self._flow_event.set()
            processes = tuple(self._processes)
        for process in reversed(processes):
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass
        for process in processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=7)
        if self._pump_thread and self._pump_thread is not threading.current_thread():
            self._pump_thread.join(timeout=2)
        self._update(state="stopped", processingPaused=False)

    def pause(self, paused):
        self.set_flow_control(self._flow_position, paused, self._playback_buffering)

    def set_flow_control(self, absolute_played, paused=False, buffering=False):
        """Record a fresh client observation for the raw-frame demand clock."""
        position = self.start_seconds if absolute_played is None else float(absolute_played)
        if not math.isfinite(position):
            position = self.start_seconds
        with self._lock:
            self._flow_position = max(self.start_seconds, position)
            self._flow_updated_at = time.monotonic()
            self._has_flow_control = True
            self._playback_paused = bool(paused)
            self._playback_buffering = bool(buffering)
            normal_high, normal_low, paused_high, paused_low = self._buffer_targets()
            if self._playback_paused:
                high, low = paused_high, paused_low
            else:
                high, low = normal_high, normal_low
            lead = max(0.0, self._state["encodedSeconds"] - (self._flow_position - self.start_seconds))
        self._update(bufferedSeconds=round(lead, 3), playbackPaused=bool(paused), playbackBuffering=bool(buffering),
                     renderAheadTargetSeconds=normal_high, renderResumeTargetSeconds=normal_low,
                     pausedRenderAheadTargetSeconds=paused_high, pausedRenderResumeTargetSeconds=paused_low,
                     activeRenderTargetSeconds=high, activeRenderResumeSeconds=low)
        self._flow_event.set()

    def _frame_budget(self, sent_frames, fps, now=None):
        """Return the next frame's delay, extrapolating only fresh playing time."""
        now = time.monotonic() if now is None else now
        with self._lock:
            age = max(0.0, now - self._flow_updated_at)
            elapsed = max(0.0, self._flow_position - self.start_seconds)
            horizon = float(setting(self.config, "flow_extrapolation_seconds", 10))
            playing = self._has_flow_control and not self._playback_paused and not self._playback_buffering
            if playing:
                elapsed += min(age, horizon)
            high, _, paused_high, _ = self._buffer_targets()
            target = paused_high if self._playback_paused else high
            # Frame zero occupies [0,1/fps), so budget its ending timestamp.
            delay = max(0.0, (sent_frames + 1) / fps - elapsed - target)
            parked = bool(delay and (not playing or age >= horizon))
            return delay, elapsed, target, age if self._has_flow_control else None, parked

    def _publish_pacing(self, sent_frames, fps, *, waiting=False):
        now = time.monotonic()
        if now - self._pacing_update_at < .5:
            return
        _, elapsed, target, age, parked = self._frame_budget(sent_frames, fps, now)
        self._pacing_update_at = now
        self._update(producerFramesSent=sent_frames, pacingLimited=bool(waiting),
                     bufferedSeconds=round(max(0.0, self._state["encodedSeconds"] - elapsed), 3),
                     estimatedPlaybackPositionSeconds=self.start_seconds + elapsed,
                     flowControlAgeSeconds=round(age, 3) if age is not None else None,
                     activeRenderTargetSeconds=target, activeRenderResumeSeconds=target,
                     processingPaused=parked, processingPauseRequested=parked)

    def _pump_frames(self, source, sink, frame_bytes, fps):
        """Pace exact raw frames; pipe backpressure limits upstream GPU work."""
        frames = 0
        # Reuse one transfer buffer. A full processed frame can be tens of
        # megabytes; read() used to allocate that much temporary Python data
        # again for every frame, without contributing to picture processing.
        read_into = getattr(source, "readinto", None)
        transfer = bytearray(min(frame_bytes, 1024 * 1024)) if callable(read_into) else None
        transfer_view = memoryview(transfer) if transfer is not None else None
        try:
            while not self._stop.is_set():
                while not self._stop.is_set():
                    delay, *_ = self._frame_budget(frames, fps)
                    if delay <= 0:
                        break
                    self._publish_pacing(frames, fps, waiting=True)
                    self._flow_event.wait(min(delay, .05))
                    self._flow_event.clear()
                if self._stop.is_set():
                    return
                remaining = frame_bytes
                while remaining and not self._stop.is_set():
                    amount = min(remaining, 1024 * 1024)
                    if transfer_view is not None:
                        count = read_into(transfer_view[:amount])
                        if count is None or count < 0 or count > amount:
                            raise RuntimeError("Invalid raw-video pipe read length")
                        view = transfer_view[:count]
                    else:
                        view = memoryview(source.read(amount))
                        count = len(view)
                    if not count:
                        if remaining != frame_bytes:
                            raise RuntimeError("Processed raw stream ended in a partial video frame")
                        return
                    while view and not self._stop.is_set():
                        written = sink.write(view)
                        if not written:
                            raise BrokenPipeError("Encoder input closed while sending a raw frame")
                        view = view[written:]
                    remaining -= count
                if self._stop.is_set():
                    return
                frames += 1
                self._publish_pacing(frames, fps)
        except Exception as error:
            if not self._stop.is_set():
                self._pump_error = error
        finally:
            source.close()
            sink.close()
            self._update(producerFramesSent=frames, pacingLimited=False)

    def _flow_loop(self):
        """Compatibility hook for old diagnostic fixtures; pacing is in the pump."""
        return

    def _reader(self, stream, progress=False):
        for raw in iter(stream.readline, b""):
            line = raw.decode("utf-8", errors="replace").strip()
            if progress and "=" in line:
                key, value = line.split("=", 1)
                if key == "frame":
                    try:
                        frames = max(self._state["encodedFrames"], int(value))
                        updates = {"encodedFrames": frames}
                        if frames and "firstEncodedFrameUnixSeconds" not in self._state:
                            updates["firstEncodedFrameUnixSeconds"] = time.time()
                        if self._state.get("outputFps"):
                            seconds = frames / self._state["outputFps"]
                            updates["encodedSeconds"] = seconds
                            if self._encoding_started is not None:
                                updates["speed"] = f"{seconds / max(time.monotonic() - self._encoding_started, .001):.3f}x"
                        self._update(**updates)
                    except ValueError:
                        pass
                elif key == "out_time_us" and not self._state.get("outputFps"):
                    try:
                        self._update(encodedSeconds=max(self._state["encodedSeconds"], int(value) / 1_000_000))
                    except ValueError:
                        pass
                elif key == "fps":
                    try:
                        self._update(fps=float(value))
                    except ValueError:
                        pass
                elif key == "speed" and not self._state.get("outputFps"):
                    self._update(speed=value)
            elif line:
                self._logs.append(_clean(line, [self.source_url] + [row if isinstance(row, str) else row.get("url", "") for row in self.subtitle_urls]))

    def _spawn(self, command, **kwargs):
        # stop() takes the same lock before its process snapshot. A stopped
        # generation can never launch another decoder/encoder after that point.
        with self._lock:
            if self._stop.is_set():
                raise RuntimeError("Media generation was stopped")
            reader = writer = input_reader = input_writer = None
            if os.name == "nt" and (kwargs.get("stdout") == subprocess.PIPE or kwargs.get("stdin") == subprocess.PIPE):
                # subprocess's default Windows anonymous pipe is only 4 KiB.
                # Raw 4K frames otherwise force thousands of writer wakeups.
                import _winapi
                import msvcrt
                size = max(65536, min(16 * 1024**2, int(setting(self.config, "pipe_buffer_bytes", 4 * 1024**2))))
                if kwargs.get("stdout") == subprocess.PIPE:
                    read_handle, write_handle = _winapi.CreatePipe(None, size)
                    reader = os.fdopen(msvcrt.open_osfhandle(read_handle, os.O_BINARY | os.O_RDONLY), "rb", buffering=0)
                    writer = os.fdopen(msvcrt.open_osfhandle(write_handle, os.O_BINARY | os.O_WRONLY), "wb", buffering=0)
                    kwargs["stdout"] = writer
                if kwargs.get("stdin") == subprocess.PIPE:
                    read_handle, write_handle = _winapi.CreatePipe(None, size)
                    input_reader = os.fdopen(msvcrt.open_osfhandle(read_handle, os.O_BINARY | os.O_RDONLY), "rb", buffering=0)
                    input_writer = os.fdopen(msvcrt.open_osfhandle(write_handle, os.O_BINARY | os.O_WRONLY), "wb", buffering=0)
                    kwargs["stdin"] = input_reader
            try:
                process = subprocess.Popen(command, creationflags=_HIDDEN, **kwargs)
            except BaseException:
                if reader:
                    reader.close()
                if input_writer:
                    input_writer.close()
                raise
            finally:
                if writer:
                    writer.close()
                if input_reader:
                    input_reader.close()
            if reader:
                process.stdout = reader
            if input_writer:
                process.stdin = input_writer
            self._processes.append(process)
        return process

    def _prepare_subtitles(self, probe, path):
        try:
            provider = setting(self.config, "subtitle_bundle_provider")
            bundle = provider(probe, path, self._stop) if callable(provider) else prepare_subtitle_bundle(self.config, self.source_url, path, source_streams=probe["streams"], subtitle_urls=self.subtitle_urls, source_start_seconds=probe["sourceStartSeconds"], stop_event=self._stop, spawn=self._spawn)
            with self._lock:
                if self._stop.is_set():
                    return
                self._update(subtitleBundleExpected=bool(bundle), subtitleBundleReady=bool(bundle), subtitleBundle=bundle, subtitleState="ready" if bundle else "none")
        except Exception as error:
            with self._lock:
                if self._stop.is_set():
                    return
                sources = [self.source_url] + [row if isinstance(row, str) else row.get("url", "") for row in self.subtitle_urls]
                detail = _clean(str(error), sources)
                self._update(subtitleBundleReady=False, subtitleBundle=None, subtitleState="error", subtitleError=detail)

    def _run(self):
        try:
            self._execute()
        except Exception as error:
            if not self._stop.is_set():
                detail = _clean(str(error), [self.source_url])
                self._update(state="error", error=detail, errorStage="video", processingPaused=False)
        finally:
            # Close the spawn gate before taking a snapshot: a concurrently
            # preparing subtitle bundle must not start a probe after cleanup.
            with self._lock:
                self._stop.set()
                processes = tuple(reversed(self._processes))
            for process in processes:
                if process.poll() is None:
                    try:
                        process.terminate()
                        process.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        process.kill()
                    except OSError:
                        pass
            if self._subtitle_thread:
                self._subtitle_thread.join()

    def _probe_source(self):
        self._update(probeStartedUnixSeconds=time.time())
        probe_request = lambda: probe_source(self.config, self.source_url, spawn=self._spawn, stop_event=self._stop)
        provider = setting(self.config, "source_probe_provider", None)
        if callable(provider):
            probe, reused = provider(probe_request, self._stop)
        else:
            probe, reused = probe_request(), False
        self._update(sourceMetadataReused=bool(reused))
        return probe

    def _execute(self):
        probe = self._probe_source()
        if self._stop.is_set():
            return
        # External capabilities stay private. Only virtual source indices and
        # display names join the catalogue; open the selected sidecar alone.
        subtitle_names = setting(self.config, "subtitle_names", [])
        if not isinstance(subtitle_names, list):
            subtitle_names = []
        streams = list(probe["streams"])
        for ordinal in range(len(self.subtitle_urls)):
            title = subtitle_names[ordinal] if ordinal < len(subtitle_names) else None
            if not isinstance(title, str) or not title.strip() or re.search(r"https?://", title, re.I):
                title = f"External subtitle {ordinal + 1}"
            streams.append({"index": 10001 + ordinal, "codec_type": "subtitle", "codec_name": "external",
                            "tags": {"title": title}, "disposition": {"default": 0}})
        audio = _select_source_stream(probe["streams"], "audio", self.audio_stream_index)
        subtitle = _select_source_stream(streams, "subtitle", self.subtitle_stream_index)
        self.audio_stream_index = audio["index"] if audio is not None else -1
        self.subtitle_stream_index = subtitle["index"] if subtitle is not None else -1
        packet_mux = subtitle is not None
        if packet_mux and not (Path(__file__).with_name("vendor") / "pyav" / "av" / "__init__.py").is_file():
            raise RuntimeError("The PC subtitle packet runtime is missing. Restore pc/vendor/pyav before playback.")
        self._update(muxMode="independent-packets" if packet_mux else "ffmpeg")
        external_subtitle = subtitle is not None and subtitle.get("codec_name") == "external"
        subtitle_url = None
        if external_subtitle:
            selected = self.subtitle_urls[self.subtitle_stream_index - 10001]
            subtitle_url = selected if isinstance(selected, str) else selected.get("url") if isinstance(selected, dict) else None
            if not isinstance(subtitle_url, str) or not subtitle_url:
                raise ValueError("The selected external subtitle source is unavailable")
        if probe["durationSeconds"] and self.start_seconds >= probe["durationSeconds"]:
            raise ValueError("Seek position is past the end of the source")
        # Recipe dimensions are known only after VS initializes. Do not publish
        # a display-sized placeholder as though it were the processed raster.
        output_metadata = {"durationSeconds": probe["durationSeconds"], "sourceWidth": probe["width"], "sourceHeight": probe["height"], "outputSizing": "processed", "sourceFps": probe["fps"], "streams": streams, "audioStreamIndex": self.audio_stream_index, "subtitleStreamIndex": self.subtitle_stream_index, "subtitleMode": "inline", "subtitleTimeBase": "stream", "subtitleDelaySeconds": 0, "subtitleBundleExpected": False, "subtitleBundleReady": False, "subtitleState": "ready" if subtitle is not None else "none", "probeReadyUnixSeconds": time.time()}
        self._update(**output_metadata)
        directory = self.output_path.parent
        directory.mkdir(parents=True, exist_ok=True)
        manifest = prepare_profile(self.config, self.profile, directory)
        # The diagnostic GPU path is gated until native-resolution pixel proof.
        gpu_atlas = self._rgb_atlas and bool(setting(self.config, "atlas_gpu_pack", False))
        if gpu_atlas:
            pack_shader = Path(__file__).with_name("rgb_atlas_pack.glsl")
            manifest["transport"] = {"gpuPacking": True, "shader": str(pack_shader.resolve()), "sha256": hashlib.sha256(pack_shader.read_bytes()).hexdigest()}
        lsfg = manifest.get("lsfg")
        lsfg_pipe = lsfg_pipe_executable(self.config) if lsfg and not self.profile["rgb"] else None
        if lsfg:
            # YUV deliveries generate after every GLSL stage, so recipe shaders
            # never run on generated frames (the desktop renderer's order).
            # Exact-RGB transports keep the VapourSynth stage before them.
            lsfg["stage"] = "after-shaders" if lsfg_pipe else "vapoursynth"
            self._update(lsfgStage=lsfg["stage"], lsfgMultiplier=int(lsfg["multiplier"]), lsfgVersion=lsfg.get("version", "3.1"))
        (directory / "processing-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        metadata_path = directory / "vs-metadata.json"
        metadata_path.unlink(missing_ok=True)
        vs_config = {"vs_script_path": manifest["vs_script_path"], "vs_script_paths": manifest["vs_script_paths"], "engine_dir": str(Path(setting(self.config, "work_dir")) / "engine-cache"), "metadata_path": str(metadata_path), "lsfg": None if lsfg_pipe else lsfg}
        config_path = directory / "vs-config.json"
        config_path.write_text(json.dumps(vs_config), encoding="utf-8")
        environment = dict(os.environ, JUB_VS_CONFIG=str(config_path), PYTHONDONTWRITEBYTECODE="1")
        private_temp = Path(setting(self.config, "work_dir")) / "tmp"
        private_temp.mkdir(parents=True, exist_ok=True)
        environment.update(TEMP=str(private_temp), TMP=str(private_temp))
        script = str(Path(__file__).with_name("vs_worker.vpy").resolve()).replace("\\", "/")
        concurrent_frames = max(1, min(16, int(setting(self.config, "vs_concurrent_frames", 4))))
        buffered_frames = max(8, concurrent_frames * 2)
        vf = f"vapoursynth=file=%{len(script.encode('utf-8'))}%{script}:buffered-frames={buffered_frames}:concurrent-frames={concurrent_frames},format=yuv420p10"
        mpv_root = Path(setting(self.config, "mpv_root"))
        mpv_executable = Path(setting(self.config, "mpv_worker_path", "mpv.exe"))
        if not mpv_executable.is_absolute():
            mpv_executable = mpv_root / mpv_executable
        # FFmpeg's source-audio reader uses the physical Matroska timeline.
        # MPV must use that same timeline rather than an ordered chapter edit.
        # VS reconstructs timestamps from frame durations. Decoder preroll
        # dropping can skip source pictures without preserving their gap in
        # that clock, making the raw export start later than copied audio.
        command = [str(mpv_executable), "--no-config", "--ordered-chapters=no", "--load-scripts=no", "--osc=no", "--ytdl=no", "--terminal=yes", "--msg-level=all=warn", "--input-terminal=no", "--input-default-bindings=no", "--input-ipc-server=" + self._ipc_pipe, "--audio=no", "--sub=no", "--hwdec=auto-copy", "--untimed=yes", "--hr-seek=yes", "--hr-seek-framedrop=no", "--ovc=rawvideo", "--of=image2", "--ofopts=update=1", "--o=pipe:1", "--ovcopts=threads=1", f"--start={self.start_seconds:.6f}", "--vf=" + vf]
        limit = setting(self.config, "max_job_seconds")
        if limit:
            command += [f"--length={float(limit):.6f}"]
        command += [self.source_url]
        # The preserved worker may live below PlayKit. Its portable VSScript /
        # Python DLLs stay in mpv_root, which cwd alone does not reliably add to
        # Windows' DLL loader. Limit this PATH change to the MPV child process.
        decoder_environment = dict(environment)
        decoder_environment["PATH"] = str(mpv_root.resolve()) + os.pathsep + environment.get("PATH", "")
        decoder = self._spawn(command, cwd=str(mpv_root), env=decoder_environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self._update(decoderStartedUnixSeconds=time.time())
        threading.Thread(target=self._reader, args=(decoder.stderr,), daemon=True).start()
        deadline = time.monotonic() + float(setting(self.config, "engine_start_timeout", 600))
        while not metadata_path.exists():
            if self._stop.wait(0.1):
                return
            if decoder.poll() is not None:
                raise RuntimeError("MPV/ONNX initialization failed: " + "\n".join(self._logs)[-3000:])
            if time.monotonic() > deadline:
                raise RuntimeError("ONNX engine initialization timed out; inspect bridge cache and processing logs")
        # A just-written file can be locked for a moment on Windows (antivirus
        # scans, the writer's rename). Retry briefly instead of failing a seek.
        for attempt in range(40):
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                break
            except (PermissionError, FileNotFoundError, ValueError):
                if attempt == 39 or self._stop.wait(0.05):
                    raise
        raw_w, raw_h = int(metadata["width"]), int(metadata["height"])
        # input_fps: frames on the raw pipe from MPV. output_fps: delivered
        # stream, which the after-shaders LSFG stage multiplies.
        input_fps = str(Fraction(str(metadata.get("fps") or probe["fpsFloat"])).limit_denominator(1001000))
        output_fps = str(Fraction(input_fps) * int(lsfg["multiplier"])) if lsfg_pipe else input_fps
        source_pipe = decoder.stdout
        desktop = manifest.get("desktopStage")
        multiplier = int(desktop.get("scale", 2)) if desktop else 1
        dimensions = _processed_dimensions(raw_w * multiplier, raw_h * multiplier,
                                           rgb_atlas=self._rgb_atlas, rgb_planes=self._rgb_planes,
                                           hardware=self._video_encoder_options[1] == "hevc_nvenc")
        out_w, out_h = dimensions["width"], dimensions["height"]
        self._update(**dimensions)
        desktop_process = None
        raw_format, raw_colorspace = "yuv420p10le", "bt709"
        if desktop:
            desktop_process = self._spawn(nvidia_export_command(self.config, desktop, raw_w, raw_h, input_fps), stdin=source_pipe, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment)
            source_pipe.close()
            source_pipe = desktop_process.stdout
            threading.Thread(target=self._reader, args=(desktop_process.stderr,), daemon=True).start()
            raw_w, raw_h = raw_w * 2, raw_h * 2
            raw_format, raw_colorspace = "x2bgr10le", "0"
        ffmpeg_head = [str(setting(self.config, "ffmpeg_path")), "-hide_banner", "-loglevel", "warning", "-nostdin", "-y"]
        render_input = ["-init_hw_device", "vulkan=bridge:0", "-filter_hw_device", "bridge", "-f", "rawvideo", "-pixel_format", raw_format, "-video_size", f"{raw_w}x{raw_h}", "-framerate", input_fps, "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", raw_colorspace]
        if desktop:
            render_input += ["-color_range", "pc"]
        render_input += ["-i", "pipe:0"]
        if lsfg_pipe:
            # The encoder reads the LSFG stage's rendered yuv420p10le stream.
            ffmpeg = ffmpeg_head + ["-f", "rawvideo", "-pixel_format", "yuv420p10le", "-video_size", f"{out_w}x{out_h}", "-framerate", output_fps, "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv", "-i", "pipe:0"]
        else:
            ffmpeg = ffmpeg_head + render_input
        # Sparse cues advance the mux scheduler only when their next packet is
        # delivered. Pacing that same input can sleep on a far-future cue while
        # raw video is choked behind its old DTS. Pace audio-only inputs alone.
        if not packet_mux:
            ffmpeg += ["-ss", f"{self.start_seconds:.6f}"]
            ffmpeg += ["-readrate", "1.25", "-readrate_initial_burst", "2"]
            ffmpeg += ["-i", self.source_url]
        fmt = ("x2bgr10le" if gpu_atlas else "gbrp10le") if self.profile["rgb"] else "yuv420p10le"
        color = "colorspace=gbr:range=full" if self.profile["rgb"] else "colorspace=bt709:range=limited"
        render = f"setpts=PTS-STARTPTS,setsar={probe['sar']},libplacebo=w={out_w}:h={out_h}:format={fmt}:{color}:color_primaries=bt709:color_trc=bt709:dithering=none"
        if manifest["shader_path"]:
            render += ":custom_shader_path='" + _filter_path(manifest["shader_path"]) + "'"
        if self._rgb_atlas:
            graph_threads = max(1, min(32, int(setting(self.config, "atlas_filter_threads", 4))))
            if gpu_atlas:
                pack = atlas_gpu_filter(out_w, out_h, _filter_path(pack_shader))
                graph = "[0:v]hwupload," + render + "," + pack + ",hwdownload,format=gray10le[atlasY];" + atlas_attach_chroma("atlasY", "atlas", out_w, out_h)
                ffmpeg += ["-filter_complex_threads", str(graph_threads), "-filter_complex", graph, "-map", "[atlas]"]
            else:
                pack_graph = planes_filter_graph if self._rgb_planes else atlas_filter_graph
                ffmpeg += ["-filter_complex_threads", str(graph_threads), "-filter_complex", "[0:v]" + render + "[rendered];" + pack_graph("rendered", "atlas"), "-map", "[atlas]"]
        elif lsfg_pipe:
            # Raw video carries no aspect ratio. Restore the one libplacebo
            # gives its output: display aspect kept, SAR scaled by the raster.
            sar = Fraction(str(probe["sar"]).replace(":", "/")) * Fraction(out_h * raw_w, out_w * raw_h)
            ffmpeg += ["-vf", f"setsar={sar.numerator}/{sar.denominator}", "-map", "0:v:0"]
        else:
            ffmpeg += ["-vf", render, "-map", "0:v:0"]
        if audio is not None and not packet_mux:
            ffmpeg += ["-map", f"1:{self.audio_stream_index}", "-c:a", "copy", "-disposition:a:0", "+default"]
        if not packet_mux:
            ffmpeg += ["-map_metadata", "1"]
        ffmpeg += self._video_encoder_options
        # The legacy bundle kept source-time cues and added start_seconds back
        # through a subtitle BSF. Inline cues must retain FFmpeg's seek offset,
        # just like copied audio; zero omits that source-clock restoration.
        ffmpeg += ["-avoid_negative_ts", "disabled"] if packet_mux else timestamp_options(0)
        # A sparse subtitle stream must not hold the first video cluster while
        # waiting for its next cue. Flush available packets after 250 ms.
        ffmpeg += ["-color_primaries", "bt709", "-color_trc", "bt709", "-fps_mode:v", "passthrough", "-max_muxing_queue_size", "4096", "-max_interleave_delta", "250000", "-flush_packets", "1", "-cluster_time_limit", "250", "-cluster_size_limit", "2097152", "-live", "1", "-f", "matroska", "-nostats"]
        if not packet_mux:
            ffmpeg += ["-progress", "pipe:1"]
        if limit:
            ffmpeg += ["-t", str(float(limit))]
        ffmpeg += ["pipe:1" if packet_mux else str(self.output_path)]
        self._encoding_started = time.monotonic()
        self._update(outputFps=float(Fraction(output_fps)))
        render_process = lsfg_process = None
        if lsfg_pipe:
            # MPV -> pump -> FFmpeg render (GLSL recipe) -> LSFG -> encoder.
            render_command = ffmpeg_head + render_input + ["-vf", render, "-map", "0:v:0", "-fps_mode", "passthrough", "-c:v", "rawvideo", "-f", "rawvideo", "-nostats", "pipe:1"]
            render_process = self._spawn(render_command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment, bufsize=0)
            threading.Thread(target=self._reader, args=(render_process.stderr,), daemon=True).start()
            flow = max(0.25, min(1.0, max(probe["width"] / out_w, probe["height"] / out_h)))
            lsfg_command = [str(lsfg_pipe), "--width", str(out_w), "--height", str(out_h),
                            "--multiplier", str(int(lsfg["multiplier"])), "--flow", f"{flow:.6f}", "--dll", str(lsfg["dll_path"])]
            if lsfg.get("version", "3.1") != "3.1":
                lsfg_command += ["--lsfg", str(lsfg["version"])]
            lsfg_process = self._spawn(lsfg_command, stdin=render_process.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment, bufsize=0)
            render_process.stdout.close()
            threading.Thread(target=self._reader, args=(lsfg_process.stderr,), daemon=True).start()
            self._update(lsfgFlowScale=round(flow, 4))
            encoder = self._spawn(ffmpeg, stdin=lsfg_process.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment, bufsize=0)
            lsfg_process.stdout.close()
            pump_sink = render_process.stdin
        else:
            encoder = self._spawn(ffmpeg, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment, bufsize=0)
            pump_sink = encoder.stdin
        result_process = encoder
        if packet_mux:
            # FFmpeg's multi-input CLI scheduler can stop raw video until the
            # next sparse subtitle cue arrives. Encode video independently and
            # copy audio/subtitle packets in an isolated, bounded mux process.
            job_path = directory / "packet-mux-job.json"
            job_path.write_text(json.dumps({
                "source_url": self.source_url,
                "audio_stream_index": self.audio_stream_index,
                "subtitle_stream_index": -1 if external_subtitle else self.subtitle_stream_index,
                "subtitle_url": subtitle_url,
                "source_start_seconds": probe["sourceStartSeconds"],
                "start_seconds": self.start_seconds,
                "duration_seconds": probe["durationSeconds"],
                "output_duration_seconds": float(limit) if limit else None,
                "output_path": str(self.output_path),
            }), encoding="utf-8")
            interpreter = Path(sys.executable)
            if interpreter.name.lower() == "pythonw.exe":
                interpreter = interpreter.with_name("python.exe")
            result_process = self._spawn(
                [str(interpreter), str(Path(__file__).with_name("packet_mux.py")), "--job", str(job_path)],
                stdin=encoder.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=environment, bufsize=0)
            encoder.stdout.close()
            threading.Thread(target=self._reader, args=(result_process.stderr,), daemon=True).start()
        frame_bytes = raw_w * raw_h * (4 if desktop else 3)
        self._pump_thread = threading.Thread(target=self._pump_frames,
                                            args=(source_pipe, pump_sink, frame_bytes, float(Fraction(input_fps))),
                                            name="media-frame-pacing", daemon=True)
        self._pump_thread.start()
        threading.Thread(target=self._reader, args=(encoder.stderr,), daemon=True).start()
        threading.Thread(target=self._reader, args=(result_process.stdout, True), daemon=True).start()
        self._update(state="running", rawWidth=raw_w, rawHeight=raw_h, processingManifest=manifest, renderingReference="libplacebo custom shader output; excludes desktop display ICC/OS composition", encoderStartedUnixSeconds=time.time())
        while result_process.poll() is None:
            if self._stop.wait(0.25):
                return
            if self._pump_error is not None:
                raise RuntimeError("Video frame pacing failed: " + str(self._pump_error))
        if self._stop.is_set():
            return
        self._pump_thread.join(timeout=2)
        if self._pump_error is not None:
            raise RuntimeError("Video frame pacing failed: " + str(self._pump_error))
        encoder_code = encoder.wait(timeout=15)
        decoder_code = decoder.wait(timeout=15)
        desktop_code = desktop_process.wait(timeout=15) if desktop_process else 0
        render_code = render_process.wait(timeout=15) if render_process else 0
        lsfg_code = lsfg_process.wait(timeout=15) if lsfg_process else 0
        if lsfg_code == LSFG_PIPE_OUTPUT_CLOSED and not encoder_code:
            # The encoder stopped reading at its own time limit; the stages
            # before it then see a closed pipe. That is not a failure.
            lsfg_code = render_code = 0
        if encoder_code or decoder_code or desktop_code or render_code or lsfg_code or result_process.returncode:
            raise RuntimeError(f"Media worker failed (mpv={decoder_code}, desktopStage={desktop_code}, render={render_code}, lsfg={lsfg_code}, encoder={encoder_code}, mux={result_process.returncode}): " + "\n".join(self._logs)[-4000:])
        if not self.output_path.is_file() or self.output_path.stat().st_size < 1024:
            raise RuntimeError("Encoder produced no playable media")
        self._update(videoComplete=True, processingPaused=False)
        if self._stop.is_set():
            return
        self._update(state="complete", processingPaused=False)
