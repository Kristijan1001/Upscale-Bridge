"""Prepare complete, source-timed subtitle bundles before playback.

Seeking a mixed video MKV can skip an already active ASS cue or a PGS display
set. Read all source subtitles once from the beginning instead. The completed
subtitle-only MKV preserves every track, font attachment and packet. Timestamps
are relative to the source's container start, matching normal video playback;
the player applies the generation's negative subtitle delay.
"""
from collections import deque
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time


SUBTITLE_CACHE_VERSION = 2


def _setting(config, name, default=None):
    return config.get(name, default) if isinstance(config, dict) else getattr(config, name, default)


def _safe_error(value):
    return re.sub(r"https?://[^\s\"'<>]+", "[media URL]", str(value))[-2500:]


def _complete_source_scan(expected_seconds, observed_seconds):
    """Require the original video, not its possibly sparse cues, to reach EOF."""
    return (math.isfinite(observed_seconds) and observed_seconds >= 0
            and observed_seconds + 2 >= expected_seconds)


def _inspect_bundle(config, path, stop_event, spawn, preparation_deadline=None):
    command = [str(_setting(config, "ffprobe_path")), "-v", "error", "-show_streams", "-of", "json", str(path)]
    if spawn is None:
        remaining = max(.01, min(30, preparation_deadline - time.monotonic())) if preparation_deadline else 30
        result = subprocess.run(command, capture_output=True, timeout=remaining, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise RuntimeError("Cannot inspect the completed subtitle bundle")
        return json.loads(result.stdout)
    # The generation owns this process too, including the final probe after
    # the full-file remux. Cancellation must finish before cache deletion.
    process = spawn(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = min(time.monotonic() + 30, preparation_deadline) if preparation_deadline else time.monotonic() + 30
    try:
        while True:
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("Subtitle preparation was cancelled")
            try:
                output, _ = process.communicate(timeout=.1)
                break
            except subprocess.TimeoutExpired:
                if time.monotonic() > deadline:
                    raise TimeoutError("Inspecting the completed subtitle bundle timed out")
        if process.returncode:
            raise RuntimeError("Cannot inspect the completed subtitle bundle")
        return json.loads(output)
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


def prepare_subtitle_bundle(config, source_url, output_path, *, source_streams=None,
                            subtitle_urls=None, source_start_seconds=None,
                            stop_event=None, spawn=None):
    """Return bundle metadata or None when no subtitle tracks were requested.

    ``spawn`` may be the Worker's process factory so cancellation and cleanup
    cover this process too. No source seek or cue clipping is performed. Only
    the main container's start offset is normalized; sidecars stay unchanged.
    The returned file is complete and atomically installed before publication.
    """
    if stop_event is not None and stop_event.is_set():
        raise InterruptedError("Subtitle preparation was cancelled")
    timeout = float(_setting(config, "subtitle_prepare_timeout_seconds", 900))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Subtitle preparation timeout must be finite and positive")
    deadline = time.monotonic() + timeout
    source_duration = float(_setting(config, "subtitle_source_duration_seconds", 0) or 0)
    if not math.isfinite(source_duration) or source_duration < 0:
        raise ValueError("The subtitle source duration must be finite and nonnegative")
    verify_source = source_duration > 0
    external = [row if isinstance(row, str) else row["url"] for row in (subtitle_urls or [])]
    if source_streams is not None and not any(row.get("codec_type") == "subtitle" for row in source_streams) and not external:
        return None
    path = Path(output_path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.stem + ".partial.mkv")
    if source_start_seconds is None:
        probe = subprocess.run([str(_setting(config, "ffprobe_path")), "-v", "error", "-show_entries", "format=start_time", "-of", "json", source_url], capture_output=True, timeout=min(30, timeout), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if probe.returncode:
            raise RuntimeError("Cannot inspect the original subtitle timeline")
        source_start_seconds = float(json.loads(probe.stdout).get("format", {}).get("start_time") or 0)
    source_start_seconds = float(source_start_seconds)
    if not math.isfinite(source_start_seconds):
        raise ValueError("The source start timestamp must be finite")
    if stop_event is not None and stop_event.is_set():
        raise InterruptedError("Subtitle preparation was cancelled")
    # Global -start_at_zero would also reset an external PGS file whose first
    # cue starts later than zero. Normalize only the main container's clock;
    # sidecars already express positions within the episode and stay intact.
    command = [str(_setting(config, "ffmpeg_path")), "-hide_banner", "-loglevel", "warning", "-nostdin", "-nostats", "-xerror", "-y", "-copyts", "-itsoffset", f"{-source_start_seconds:.9f}", "-i", source_url]
    for url in external:
        command += ["-i", url]
    command += ["-map", "0:s?", "-map", "0:t?"]
    for index in range(1, len(external) + 1):
        command += ["-map", f"{index}:s?"]
    command += ["-map_metadata", "0", "-map_chapters", "-1", "-c", "copy", "-copypriorss:s", "1", "-avoid_negative_ts", "disabled", "-f", "matroska", str(temporary)]
    if verify_source:
        # A clean FFmpeg exit can still follow premature HTTP EOF. Count the
        # original video packet timeline independently of the subtitle output:
        # sparse signs/songs may legitimately have no late subtitle cues.
        # This reuses the same demuxer and performs no video decode/encode.
        command += ["-map", "0:v:0", "-c:v", "copy", "-an", "-sn", "-dn",
                    "-stats_mux_pre:v:0", "pipe:1", "-stats_mux_pre_fmt:v:0", "{t}",
                    "-map_metadata", "-1", "-map_chapters", "-1", "-f", "null", os.devnull]
    options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE if verify_source else subprocess.DEVNULL, "stderr": subprocess.PIPE}
    if spawn is None:
        process = subprocess.Popen(command, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **options)
    else:
        process = spawn(command, **options)
    lines = deque(maxlen=40)

    def drain():
        for line in iter(process.stderr.readline, b""):
            lines.append(line.decode("utf-8", "replace").strip()[:2000])

    reader = threading.Thread(target=drain, name="subtitle-bundle-log", daemon=True)
    reader.start()
    observed_source = [0.0, 0]

    def drain_source_packets():
        for line in iter(process.stdout.readline, b""):
            try:
                seconds = float(line.strip())
                if math.isfinite(seconds):
                    observed_source[0] = max(observed_source[0], seconds)
                    observed_source[1] += 1
            except ValueError:
                continue

    packet_reader = threading.Thread(target=drain_source_packets, name="subtitle-source-packets", daemon=True) if verify_source else None
    if packet_reader:
        packet_reader.start()
    maximum_bytes = int(_setting(config, "subtitle_bundle_max_bytes", 256 * 1024**2))
    try:
        while process.poll() is None:
            if stop_event is not None and stop_event.wait(.1):
                raise InterruptedError("Subtitle preparation was cancelled")
            if time.monotonic() > deadline:
                raise TimeoutError(f"Preparing the complete subtitle tracks timed out after {int(timeout)} seconds")
            if maximum_bytes > 0 and temporary.is_file() and temporary.stat().st_size > maximum_bytes:
                raise RuntimeError("The complete subtitle bundle exceeds the configured subtitle-cache allowance")
            if stop_event is None:
                time.sleep(.1)
        reader.join(timeout=2)
        if packet_reader:
            packet_reader.join(timeout=2)
        if process.returncode:
            detail = "\n".join(lines)
            if source_streams is None and not external and "does not contain any stream" in detail:
                return None
            raise RuntimeError("Cannot prepare the original subtitle tracks: " + _safe_error(detail))
        if verify_source and (not observed_source[1] or not _complete_source_scan(source_duration, observed_source[0])):
            raise RuntimeError(f"The original media read ended early while preparing subtitles ({observed_source[0]:.1f} of {source_duration:.1f} seconds); the incomplete bundle was discarded")
        if not temporary.is_file() or not temporary.stat().st_size:
            raise RuntimeError("Subtitle preparation produced no usable bundle")
        if maximum_bytes > 0 and temporary.stat().st_size > maximum_bytes:
            raise RuntimeError("The complete subtitle bundle exceeds the configured subtitle-cache allowance")
        streams = _inspect_bundle(config, temporary, stop_event, spawn, deadline).get("streams", [])
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("Subtitle preparation was cancelled")
        tracks = [row for row in streams if row.get("codec_type") == "subtitle"]
        if not tracks:
            return None
        fonts = [row for row in streams if row.get("codec_type") == "attachment"]
        temporary.replace(path)
        return {"path": str(path), "tracks": tracks, "fonts": fonts, "bytes": path.stat().st_size, "timeBase": "source", "sourceStartSeconds": source_start_seconds,
                "completeSourceRead": verify_source, "sourceDurationSeconds": source_duration, "sourceReadSeconds": round(observed_source[0], 6) if verify_source else None,
                "sourceReadPackets": observed_source[1] if verify_source else None}
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        reader.join(timeout=2)
        if packet_reader:
            packet_reader.join(timeout=2)
            process.stdout.close()
        process.stderr.close()
        temporary.unlink(missing_ok=True)


class SharedSubtitleJob:
    """One source-clock scan shared by successive video generations.

    Generation cancellation ends only its waiter. The job has its own process
    gate and cancellation event, so seeking or changing presets cannot restart
    an unfinished scan. Source URLs are loopback capabilities and are never
    written to the reusable completed-bundle metadata.
    """
    def __init__(self, config, source_urls, output_path, probe, *, prepare=None):
        self.config = dict(config)
        timeout = float(self.config.get("subtitle_prepare_timeout_seconds", 180))
        if not math.isfinite(timeout):
            raise ValueError("Subtitle preparation timeout must be finite")
        self.config["subtitle_prepare_timeout_seconds"] = max(30, min(900, timeout))
        self.source_urls = list(source_urls)
        self.output_path = Path(output_path).resolve()
        self.metadata_path = self.output_path.with_suffix(".json")
        self.probe = probe
        self.config["subtitle_source_duration_seconds"] = float(probe.get("durationSeconds") or 0)
        self.prepare = prepare or prepare_subtitle_bundle
        self.stop_event = threading.Event()
        self.done = threading.Event()
        self.lock = threading.RLock()
        self.processes = []
        self.thread = None
        self.bundle = None
        self.error = None
        self.waiters = 0
        self.created = self.touched = time.monotonic()
        self.state = "preparing"
        self.cache_hit = False

    def start(self):
        with self.lock:
            if self.thread is not None or self.done.is_set():
                return self
            if self.stop_event.is_set():
                self.error, self.state = "Subtitle preparation was cancelled", "error"
                self.done.set()
                return self
            try:
                saved = json.loads(self.metadata_path.read_text(encoding="utf-8"))
                if (saved.get("version") == SUBTITLE_CACHE_VERSION and saved.get("completeSourceRead") is True
                        and int(saved.get("sourceReadPackets") or 0) > 0
                        and _complete_source_scan(self.config["subtitle_source_duration_seconds"], float(saved.get("sourceReadSeconds") or 0))
                        and self.output_path.is_file() and self.output_path.stat().st_size == saved.get("bytes") and saved.get("tracks")):
                    self.bundle = {key: value for key, value in saved.items() if key != "version"}
                    self.bundle["path"] = str(self.output_path)
                    self.state, self.cache_hit = "ready", True
                    self.done.set()
                    return self
            except (OSError, ValueError, TypeError, AttributeError):
                pass
            self.output_path.parent.mkdir(parents=True, exist_ok=True)
            self.thread = threading.Thread(target=self._run, name="shared-source-subtitles", daemon=True)
            self.thread.start()
        return self

    def _spawn(self, command, **options):
        with self.lock:
            if self.stop_event.is_set():
                raise InterruptedError("Subtitle preparation was cancelled")
            process = subprocess.Popen(command, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **options)
            self.processes.append(process)
            return process

    def _run(self):
        try:
            bundle = self.prepare(
                self.config, self.source_urls[0], self.output_path,
                source_streams=self.probe["streams"], subtitle_urls=self.source_urls[1:],
                source_start_seconds=self.probe.get("sourceStartSeconds", 0),
                stop_event=self.stop_event, spawn=self._spawn,
            )
            if self.stop_event.is_set():
                raise InterruptedError("Subtitle preparation was cancelled")
            if bundle:
                saved = {key: value for key, value in bundle.items() if key != "path"}
                # Do not persist URLs or credentials from unexpected track tags.
                def scrub(value):
                    if isinstance(value, str):
                        return _safe_error(value)
                    if isinstance(value, list):
                        return [scrub(item) for item in value]
                    if isinstance(value, dict):
                        return {key: scrub(item) for key, item in value.items()}
                    return value
                saved = scrub(saved)
                temporary = self.metadata_path.with_suffix(".partial.json")
                temporary.write_text(json.dumps({"version": SUBTITLE_CACHE_VERSION, **saved}), encoding="utf-8")
                temporary.replace(self.metadata_path)
            with self.lock:
                self.bundle = bundle
                self.state = "ready" if bundle else "none"
        except Exception as error:
            with self.lock:
                self.error = _safe_error(error)
                self.state = "error"
        finally:
            self.done.set()

    def wait_copy(self, destination, waiter_stop):
        with self.lock:
            self.waiters += 1
            self.touched = time.monotonic()
        try:
            while not self.done.wait(.1):
                if waiter_stop is not None and waiter_stop.is_set():
                    raise InterruptedError("This video generation stopped waiting for subtitles")
            if waiter_stop is not None and waiter_stop.is_set():
                raise InterruptedError("This video generation stopped waiting for subtitles")
            with self.lock:
                bundle, error = self.bundle, self.error
            if error:
                raise RuntimeError(error)
            if not bundle:
                return None
            path = Path(destination).resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(path.stem + ".shared.mkv")
            temporary.unlink(missing_ok=True)
            try:
                try:
                    os.link(self.output_path, temporary)
                except OSError:
                    shutil.copyfile(self.output_path, temporary)
                if waiter_stop is not None and waiter_stop.is_set():
                    raise InterruptedError("This video generation stopped waiting for subtitles")
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
            return {**bundle, "path": str(path), "sharedSourceCache": True, "preparationSeconds": round(time.monotonic() - self.created, 3)}
        finally:
            with self.lock:
                self.waiters -= 1
                self.touched = time.monotonic()

    def stop(self):
        with self.lock:
            self.stop_event.set()
            processes = tuple(self.processes)
            if self.thread is None and not self.done.is_set():
                self.error, self.state = "Subtitle preparation was cancelled", "error"
                self.done.set()
        for process in processes:
            if process.poll() is None:
                try:
                    process.terminate()
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
                except OSError:
                    pass
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=7)
