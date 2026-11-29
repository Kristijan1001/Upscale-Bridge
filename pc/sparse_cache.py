"""Reclaim consumed cache bytes without changing a growing MKV's offsets.

The caller MUST serialize HTTP reader registration/range validation and its
minimum-consumed-offset calculation with reclaim(). Bytes may be discarded only
after every active reader has consumed them. Never use this on original media.

Microsoft references:
https://learn.microsoft.com/windows/win32/api/winioctl/ni-winioctl-fsctl_set_sparse
https://learn.microsoft.com/windows/win32/api/winioctl/ni-winioctl-fsctl_set_zero_data
https://learn.microsoft.com/windows/win32/api/fileapi/nf-fileapi-getcompressedfilesizew
Control codes derive from Microsoft's winioctl.h: FILE_DEVICE_FILE_SYSTEM=9,
function49/ANY_ACCESS and function50/WRITE_DATA, both METHOD_BUFFERED.
"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
import os
from pathlib import Path
import threading

MiB = 1024 * 1024
FSCTL_SET_SPARSE = (9 << 16) | (49 << 2)  # 0x000900C4
FSCTL_SET_ZERO_DATA = (9 << 16) | (2 << 14) | (50 << 2)  # 0x000980C8


class _ZeroData(ctypes.Structure):
    _fields_ = [("FileOffset", ctypes.c_longlong), ("BeyondFinalZero", ctypes.c_longlong)]


def _wide_path(path):
    value = str(Path(path).resolve())
    if value.startswith("\\\\?\\"):
        return value
    if value.startswith("\\\\"):
        return "\\\\?\\UNC\\" + value[2:]
    return "\\\\?\\" + value


class _WindowsBackend:
    def __init__(self):
        from ctypes import wintypes
        self.wintypes = wintypes
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        self.api.CreateFileW.restype = wintypes.HANDLE
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]
        self.api.CloseHandle.restype = wintypes.BOOL
        self.api.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        self.api.DeviceIoControl.restype = wintypes.BOOL
        self.api.GetCompressedFileSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        self.api.GetCompressedFileSizeW.restype = wintypes.DWORD

        class FileInformation(ctypes.Structure):
            _fields_ = [("attributes", wintypes.DWORD), ("creation", wintypes.FILETIME), ("access", wintypes.FILETIME), ("modified", wintypes.FILETIME), ("volume", wintypes.DWORD), ("sizeHigh", wintypes.DWORD), ("sizeLow", wintypes.DWORD), ("links", wintypes.DWORD), ("indexHigh", wintypes.DWORD), ("indexLow", wintypes.DWORD)]
        self.FileInformation = FileInformation
        self.api.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(FileInformation)]
        self.api.GetFileInformationByHandle.restype = wintypes.BOOL

    @contextmanager
    def opened(self, path):
        # OPEN_EXISTING only: this helper never creates/truncates a cache file.
        # Share READ|WRITE|DELETE so the writer and HTTP readers can stay open.
        handle = self.api.CreateFileW(_wide_path(path), 0xC0000000, 0x7, None, 3, 0x80, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield handle
        finally:
            self.api.CloseHandle(handle)

    def identity(self, handle):
        info = self.FileInformation()
        if not self.api.GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        return info.volume, (info.indexHigh << 32) | info.indexLow

    def _ioctl(self, handle, code, data=None):
        returned = self.wintypes.DWORD()
        pointer = ctypes.byref(data) if data is not None else None
        size = ctypes.sizeof(data) if data is not None else 0
        if not self.api.DeviceIoControl(handle, code, pointer, size, None, 0, ctypes.byref(returned), None):
            raise ctypes.WinError(ctypes.get_last_error())

    def enable(self, handle):
        # Microsoft documents NULL input as SetSparse=TRUE.
        self._ioctl(handle, FSCTL_SET_SPARSE)

    def zero(self, handle, start, end):
        self._ioctl(handle, FSCTL_SET_ZERO_DATA, _ZeroData(start, end))

    def allocated(self, path):
        high = self.wintypes.DWORD()
        ctypes.set_last_error(0)
        low = self.api.GetCompressedFileSizeW(_wide_path(path), ctypes.byref(high))
        error = ctypes.get_last_error()
        if low == 0xFFFFFFFF and error:
            raise ctypes.WinError(error)
        return (high.value << 32) | low


def _windows_backend():
    return _WindowsBackend() if os.name == "nt" else None


class SparseCache:
    """Discard an aligned prefix *behind* every reader and a safety margin.

    `reclaim(consumed_offset)` takes the minimum absolute byte offset consumed
    by ALL currently active HTTP readers. Pass None when no readers exist.
    It subtracts retain_bytes itself. The caller must reject new HTTP ranges
    intersecting [header_bytes, evicted_before), since sparse holes read as zero.
    End offsets accepted by overlaps_evicted() are EXCLUSIVE.
    """
    def __init__(self, path, header_bytes=16 * MiB, retain_bytes=64 * MiB, alignment=64 * 1024):
        self.path = Path(path).resolve()
        self.alignment = int(alignment)
        if self.alignment < 4096 or self.alignment & (self.alignment - 1):
            raise ValueError("Sparse-cache alignment must be a power of two of at least 4096 bytes")
        if int(header_bytes) < 0 or int(retain_bytes) < 0:
            raise ValueError("Sparse-cache header and retention sizes cannot be negative")
        self.header_bytes = ((int(header_bytes) + self.alignment - 1) // self.alignment) * self.alignment
        self.retain_bytes = int(retain_bytes)
        self.evicted_before = 0
        self.supported = False
        self.last_error = None
        self.allocation_error = None
        self.allocation_is_physical = False
        self._identity = None
        self._permanent_failure = False
        self._lock = threading.RLock()
        try:
            self._backend = _windows_backend()
        except (OSError, AttributeError) as error:
            self._backend = None
            self.last_error = str(error)
        if self._backend is None:
            self._permanent_failure = True
            self.last_error = self.last_error or "Windows sparse-file APIs are unavailable; no cache bytes will be discarded"
        elif self.path.is_file():
            self.enable()

    def _same_file(self, handle):
        current = self._backend.identity(handle)
        if self._identity is None:
            self._identity = current
        elif self._identity != current:
            self._permanent_failure = True
            self.supported = False
            raise OSError("Cache file identity changed; refusing to discard bytes from a replacement file")

    def enable(self):
        """Lazily enable once the encoder creates the file; never create it."""
        with self._lock:
            if self.supported:
                return True
            if self._permanent_failure or not self.path.is_file():
                return False
            try:
                with self._backend.opened(self.path) as handle:
                    self._same_file(handle)
                    self._backend.enable(handle)
                self.supported = True
                self.last_error = None
                return True
            except OSError as error:
                self.last_error = str(error)
                # An unsupported filesystem is permanent for this generation.
                # Sharing/access errors may disappear after writer startup.
                if getattr(error, "winerror", None) in {1, 50}:
                    self._permanent_failure = True
                return False

    def reclaim(self, consumed_offset):
        with self._lock:
            if consumed_offset is None:
                return self.evicted_before
            consumed = max(0, int(consumed_offset))
            if not self.enable():
                return self.evicted_before
            try:
                size = self.path.stat().st_size
                # Never extend the file or touch the writer's unconsumed tail.
                safe_end = max(0, min(consumed, size) - self.retain_bytes)
                safe_end = (safe_end // self.alignment) * self.alignment
                start = max(self.header_bytes, self.evicted_before)
                if safe_end <= start:
                    return self.evicted_before
                with self._backend.opened(self.path) as handle:
                    self._same_file(handle)
                    self._backend.zero(handle, start, safe_end)
                # Publish only after the exact requested operation succeeds.
                self.evicted_before = safe_end
                self.last_error = None
            except OSError as error:
                self.last_error = str(error)
                if getattr(error, "winerror", None) in {1, 50}:
                    self.supported = False
                    self._permanent_failure = True
            return self.evicted_before

    def set_retention(self, retain_bytes):
        """Update retained history; already reclaimed bytes cannot be restored.

        The service holds reader_lock while changing this value and reclaiming,
        just as it does for the periodic reclamation/range-registration path.
        Headers and unread bytes remain governed by reclaim(), not this limit.
        """
        if isinstance(retain_bytes, bool) or not isinstance(retain_bytes, int) or retain_bytes < 0:
            raise ValueError("Sparse-cache retention must be a non-negative integer")
        with self._lock:
            self.retain_bytes = retain_bytes

    def overlaps_evicted(self, start, end=None):
        with self._lock:
            start = max(0, int(start))
            end = None if end is None else max(start, int(end))
            if end is not None and end == start:
                return False
            return bool(self.evicted_before > self.header_bytes and start < self.evicted_before and (end is None or end > self.header_bytes))

    def allocated_size(self):
        """Physical storage, or a conservative logical-size fallback on error."""
        with self._lock:
            try:
                logical = self.path.stat().st_size
            except FileNotFoundError:
                return 0
            if self._backend is not None:
                try:
                    size = self._backend.allocated(self.path)
                    self.allocation_is_physical = True
                    self.allocation_error = None
                    return size
                except OSError as error:
                    self.allocation_error = str(error)
            self.allocation_is_physical = False
            return logical
