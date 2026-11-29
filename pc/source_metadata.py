"""Small, private cache for successfully probed, revalidated media metadata."""
from collections import OrderedDict
from copy import deepcopy
import threading
import time


def source_identity(total, etag, modified):
    """Size alone cannot prove that a URL still points to the same media."""
    if not isinstance(total, int) or isinstance(total, bool) or total <= 0:
        return None
    etag = etag if isinstance(etag, str) and etag and not etag.startswith("W/") else None
    modified = modified if isinstance(modified, str) and modified else None
    return (total, etag, modified) if etag or modified else None


class SourceMetadataCache:
    def __init__(self, max_entries=8, ttl_seconds=300, clock=time.monotonic):
        self.max_entries, self.ttl_seconds, self.clock = max_entries, ttl_seconds, clock
        self._entries = OrderedDict()
        self._lock = threading.RLock()

    def get_or_probe(self, key, probe, identity, stop):
        """identity(True) rechecks upstream headers; False uses probe headers.

        Callers bind keys to exact authorized source URLs and owner. Nothing is
        persisted, and failed/cancelled probes never populate this cache.
        """
        if stop.is_set():
            raise InterruptedError("Source probing was cancelled")
        with self._lock:
            entry = self._entries.get(key)
            if entry and self.clock() - entry[0] > self.ttl_seconds:
                self._entries.pop(key)
                entry = None
        if entry:
            try:
                current_identity = identity(True)
            except InterruptedError:
                raise
            except (OSError, ValueError):
                current_identity = None
            if stop.is_set():
                raise InterruptedError("Source probing was cancelled")
            if current_identity is not None and current_identity == entry[1]:
                with self._lock:
                    if key in self._entries:
                        self._entries.move_to_end(key)
                return deepcopy(entry[2]), True
            with self._lock:
                if self._entries.get(key) is entry:
                    self._entries.pop(key)
        result = probe()
        if stop.is_set():
            raise InterruptedError("Source probing was cancelled")
        current_identity = identity(False)
        if current_identity is not None:
            with self._lock:
                self._entries[key] = (self.clock(), current_identity, deepcopy(result))
                self._entries.move_to_end(key)
                while len(self._entries) > self.max_entries:
                    self._entries.popitem(last=False)
        return result, False
