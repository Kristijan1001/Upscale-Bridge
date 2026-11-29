"""Find the desktop PlayKit MPV the owner is watching, for "Continue on tablet".

PlayKit's Custom_Upscale_Bridge_Handoff.lua registers each MPV process as
%TEMP%/jub-desktop-mpv-<pid>.json containing only its pid and IPC pipe name.
This module queries that pipe in memory. Paths and stream URLs (Jellyfin URLs
can carry API keys) stay inside the engine; the tablet only sees a title and
times, and can never name a file itself.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import time

REGISTRATION_GLOB = "jub-desktop-mpv-*.json"


class PlayerUnavailable(Exception):
    pass


class MpvPipe:
    """Minimal JSON IPC client for an MPV named pipe, with real timeouts."""

    def __init__(self, name, timeout=1.0):
        import _winapi
        self._winapi = _winapi
        self.timeout = timeout
        self._buffer = b""
        self._next_id = 0
        for attempt in range(2):
            try:
                self.handle = _winapi.CreateFile(
                    name, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE, 0, _winapi.NULL,
                    _winapi.OPEN_EXISTING, _winapi.FILE_FLAG_OVERLAPPED, _winapi.NULL)
                return
            except OSError as error:
                if getattr(error, "winerror", None) != 231 or attempt:  # ERROR_PIPE_BUSY
                    raise PlayerUnavailable("The desktop player is not reachable") from None
                try:
                    _winapi.WaitNamedPipe(name, int(timeout * 1000))
                except OSError:
                    raise PlayerUnavailable("The desktop player is busy") from None

    def close(self):
        handle, self.handle = getattr(self, "handle", None), None
        if handle is not None:
            self._winapi.CloseHandle(handle)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _read_line(self, deadline):
        winapi = self._winapi
        while b"\n" not in self._buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PlayerUnavailable("The desktop player did not answer")
            overlapped, error = winapi.ReadFile(self.handle, 65536, overlapped=True)
            if error == winapi.ERROR_IO_PENDING:
                if winapi.WaitForSingleObject(overlapped.event, max(1, int(remaining * 1000))) != winapi.WAIT_OBJECT_0:
                    overlapped.cancel()
                    try:
                        overlapped.GetOverlappedResult(True)
                    except OSError:
                        pass
                    raise PlayerUnavailable("The desktop player did not answer")
            try:
                count, error = overlapped.GetOverlappedResult(True)
            except OSError:
                raise PlayerUnavailable("The desktop player closed its connection") from None
            data = bytes(overlapped.getbuffer())
            if not data:
                raise PlayerUnavailable("The desktop player closed its connection")
            self._buffer += data
            if len(self._buffer) > 8 * 1024 * 1024:
                raise PlayerUnavailable("The desktop player answer is too large")
        line, self._buffer = self._buffer.split(b"\n", 1)
        return line

    def command(self, *arguments):
        self._next_id += 1
        request_id = self._next_id
        payload = (json.dumps({"command": list(arguments), "request_id": request_id}) + "\n").encode("utf-8")
        overlapped, _ = self._winapi.WriteFile(self.handle, payload, overlapped=True)
        try:
            overlapped.GetOverlappedResult(True)
        except OSError:
            raise PlayerUnavailable("The desktop player closed its connection") from None
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                message = json.loads(self._read_line(deadline))
            except ValueError:
                continue
            if message.get("request_id") != request_id:
                continue  # an event, or another client's traffic
            if message.get("error") != "success":
                raise PlayerUnavailable(str(message.get("error") or "Command failed"))
            return message.get("data")

    def get(self, name, default=None):
        try:
            return self.command("get_property", name)
        except PlayerUnavailable as error:
            if "property" in str(error):
                return default
            raise


def _registrations(directory=None):
    folder = Path(directory or tempfile.gettempdir())
    rows = []
    for path in folder.glob(REGISTRATION_GLOB):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            pid, pipe = int(data["pid"]), str(data["ipc"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not pipe.startswith("\\\\.\\pipe\\") or len(pipe) > 256:
            continue
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        rows.append({"pid": pid, "ipc": pipe, "registered": modified, "file": path})
    return rows


def _selected_ff_index(tracks, kind):
    """Absolute source stream index of the selected internal track, -1 for off."""
    selected = next((track for track in tracks or [] if track.get("type") == kind and track.get("selected")), None)
    if selected is None:
        return -1
    if selected.get("external") or not isinstance(selected.get("ff-index"), int):
        return None  # unknown to the source probe; let the PC choose its default
    return selected["ff-index"]


def read_player(registration, timeout=0.8):
    """Live state of one registered MPV, or None if it is idle/unreachable."""
    with MpvPipe(registration["ipc"], timeout) as player:
        if player.get("pid") != registration["pid"]:
            return None
        if player.get("idle-active", True):
            return None
        path = player.get("path")
        if not isinstance(path, str) or not path:
            return None
        directory = player.get("working-directory") or ""
        if "://" not in path and not os.path.isabs(path) and directory:
            path = os.path.normpath(os.path.join(directory, path))
        tracks = player.get("track-list") or []
        position = player.get("time-pos")
        duration = player.get("duration")
        title = str(player.get("media-title") or "")
        if "://" not in path and title in ("", Path(path).name):
            title = Path(path).stem  # untagged local file: its name without extension
        # What MPV actually opened: PlayKit scripts resolve torbox://, .torrent
        # and similar entries to a direct HTTPS URL here.
        opened = player.get("stream-open-filename")
        stream = opened if isinstance(opened, str) and opened.lower().startswith(("http://", "https://")) else None
        playlist = player.get("playlist") or []
        titles = [str(item.get("title") or Path(str(item.get("filename") or "")).stem or f"Item {number + 1}")[:200]
                  for number, item in enumerate(playlist[:1000]) if isinstance(item, dict)]
        index = player.get("playlist-pos")
        return {
            "pid": registration["pid"], "ipc": registration["ipc"], "registered": registration["registered"],
            "path": path, "stream": stream, "playlist": titles,
            "playlistIndex": index if isinstance(index, int) else -1,
            "title": title[:512],
            "positionSeconds": float(position) if isinstance(position, (int, float)) else 0.0,
            "durationSeconds": float(duration) if isinstance(duration, (int, float)) else None,
            "paused": bool(player.get("pause", False)),
            "audioStreamIndex": _selected_ff_index(tracks, "audio"),
            "subtitleStreamIndex": _selected_ff_index(tracks, "sub"),
        }


def current_player(directory=None, timeout=0.8):
    """The desktop video to continue: a playing one first, else the newest."""
    if os.name != "nt":
        return None
    players = []
    for registration in _registrations(directory):
        try:
            state = read_player(registration, timeout)
        except PlayerUnavailable as error:
            state = None
            # A crashed MPV leaves its registration but no pipe. Our own script
            # wrote the file; drop it once it is clearly stale.
            if "not reachable" in str(error) and time.time() - registration["registered"] > 60:
                try:
                    registration["file"].unlink()
                except OSError:
                    pass
        except OSError:
            state = None
        if state is None:
            continue
        players.append(state)
    if not players:
        return None
    return sorted(players, key=lambda item: (not item["paused"], item["registered"]))[-1]


current = current_player


def _entry_path(filename, directory):
    if "://" not in filename and not os.path.isabs(filename) and directory:
        return os.path.normpath(os.path.join(directory, filename))
    return filename


def resolve_entry(player, index, timeout=45.0):
    """Playlist entry `index` as a source, leaving desktop MPV where it is when
    the entry is a plain file or link. Entries only MPV's scripts can resolve
    (torbox://...) are opened there, paused."""
    with MpvPipe(player["ipc"], 2.0) as pipe:
        if pipe.get("pid") != player["pid"]:
            raise PlayerUnavailable("The desktop player changed")
        playlist = pipe.get("playlist") or []
        directory = pipe.get("working-directory") or ""
    if not 0 <= index < len(playlist) or not isinstance(playlist[index], dict):
        raise PlayerUnavailable("That playlist entry does not exist")
    filename = str(playlist[index].get("filename") or "")
    if "://" in filename and not filename.lower().startswith(("http://", "https://")):
        return play_entry(player, index, timeout)
    path = _entry_path(filename, directory)
    title = str(playlist[index].get("title") or "") or (Path(path).stem if "://" not in path else path.rstrip("/").rsplit("/", 1)[-1])
    titles = [str(item.get("title") or Path(str(item.get("filename") or "")).stem or f"Item {number + 1}")[:200]
              for number, item in enumerate(playlist[:1000]) if isinstance(item, dict)]
    return {"pid": player["pid"], "ipc": player["ipc"], "registered": player.get("registered", 0),
            "path": path, "stream": path if "://" in path else None, "playlist": titles, "playlistIndex": index,
            "title": title[:512], "positionSeconds": 0.0, "durationSeconds": None, "paused": True,
            "audioStreamIndex": None, "subtitleStreamIndex": None}


def play_entry(player, index, timeout=45.0):
    """Open playlist entry `index` in desktop MPV, paused, and return its state.

    MPV's own scripts resolve the entry (torbox://, .torrent, STRM...), so the
    engine gets a playable source for anything the desktop player can open.
    """
    with MpvPipe(player["ipc"], 2.0) as pipe:
        if pipe.get("pid") != player["pid"]:
            raise PlayerUnavailable("The desktop player changed")
        pipe.command("set_property", "pause", True)
        pipe.command("playlist-play-index", int(index))
    registration = {"pid": player["pid"], "ipc": player["ipc"], "registered": player.get("registered", 0)}
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.4)
        try:
            state = read_player(registration, 1.0)
        except PlayerUnavailable:
            continue
        if state and state["playlistIndex"] == index and state["durationSeconds"] and (state["stream"] or "://" not in state["path"]):
            return state
    raise PlayerUnavailable("The desktop player did not open that playlist entry in time")


def pause_and_read(player, timeout=1.0):
    """Pause the desktop player and return its exact paused position."""
    with MpvPipe(player["ipc"], timeout) as pipe:
        if pipe.get("pid") != player["pid"] or pipe.get("path") is None:
            raise PlayerUnavailable("The desktop video changed")
        pipe.command("set_property", "pause", True)
        position = pipe.get("time-pos")
        try:
            pipe.command("show-text", "Continued on tablet", 3000)
        except PlayerUnavailable:
            pass
        return float(position) if isinstance(position, (int, float)) else player["positionSeconds"]


def return_to(player, path, seconds, index=None, timeout=1.0):
    """Leave desktop MPV paused where the tablet stopped.

    If the tablet moved to another entry of the PC playlist, switch to that
    entry first. Nothing changes when the PC now plays something else.
    """
    with MpvPipe(player["ipc"], timeout) as pipe:
        if pipe.get("pid") != player["pid"] or pipe.get("idle-active", True):
            return False
        directory = pipe.get("working-directory") or ""
        if _entry_path(str(pipe.get("path") or ""), directory) != path:
            playlist = pipe.get("playlist") or []
            if (not isinstance(index, int) or not 0 <= index < len(playlist) or not isinstance(playlist[index], dict)
                    or _entry_path(str(playlist[index].get("filename") or ""), directory) != path):
                return False
            pipe.command("set_property", "pause", True)
            pipe.command("playlist-play-index", index)
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                time.sleep(0.3)
                if pipe.get("playlist-pos") == index and pipe.get("duration") is not None:
                    break
            else:
                return False
        pipe.command("seek", float(seconds), "absolute+exact")
        minutes, rest = divmod(int(seconds), 60)
        hours, minutes = divmod(minutes, 60)
        stamp = f"{hours}:{minutes:02d}:{rest:02d}" if hours else f"{minutes}:{rest:02d}"
        try:
            pipe.command("show-text", f"Back from tablet at {stamp}", 4000)
        except PlayerUnavailable:
            pass
        return True
