import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "pc"))
from sparse_cache import MiB, SparseCache


class SparseCacheTests(unittest.TestCase):
    def setUp(self):
        root = (PROJECT / ".private" / "sparse-unit-tests").resolve()
        root.relative_to(PROJECT)
        root.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(dir=root)
        Path(self.directory.name).resolve().relative_to(root)
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "synthetic.bin"
        self.pattern = bytes(range(256)) * 4096
        with self.path.open("wb") as stream:
            for _ in range(8):
                stream.write(self.pattern[:MiB])

    def test_unsupported_platform_does_not_zero_any_data(self):
        before = self.path.read_bytes()
        with patch("sparse_cache._windows_backend", return_value=None):
            cache = SparseCache(self.path, header_bytes=0, retain_bytes=0)
            self.assertEqual(cache.reclaim(self.path.stat().st_size), 0)
            self.assertFalse(cache.supported)
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(cache.allocated_size(), len(before))
            self.assertFalse(cache.allocation_is_physical)

    @unittest.skipUnless(os.name == "nt", "Requires actual Windows sparse APIs")
    def test_reclamation_preserves_header_margin_and_unconsumed_tail(self):
        before = self.path.read_bytes()
        cache = SparseCache(self.path, header_bytes=MiB, retain_bytes=2 * MiB)
        if not cache.supported:
            self.skipTest(cache.last_error)
        self.assertEqual(cache.reclaim(None), 0)
        self.assertEqual(cache.reclaim(-1), 0)
        consumed = 5 * MiB + 17
        self.assertEqual(cache.reclaim(consumed), 3 * MiB)
        after = self.path.read_bytes()
        self.assertEqual(len(after), len(before))
        self.assertEqual(after[:MiB], before[:MiB])
        self.assertEqual(after[MiB:3 * MiB], bytes(2 * MiB))
        self.assertEqual(after[3 * MiB:], before[3 * MiB:])
        self.assertFalse(cache.overlaps_evicted(0, MiB))
        self.assertTrue(cache.overlaps_evicted(MiB, 3 * MiB))
        self.assertTrue(cache.overlaps_evicted(0, None))
        self.assertFalse(cache.overlaps_evicted(3 * MiB, None))
        self.assertFalse(cache.overlaps_evicted(2 * MiB, 2 * MiB))
        # A late/slower reader cannot move the eviction boundary backwards.
        self.assertEqual(cache.reclaim(MiB), 3 * MiB)

    @unittest.skipUnless(os.name == "nt", "Requires actual Windows sparse APIs")
    def test_live_retention_change_keeps_header_unread_tail_and_eviction_boundary(self):
        before = self.path.read_bytes()
        cache = SparseCache(self.path, header_bytes=MiB, retain_bytes=2 * MiB)
        if not cache.supported:
            self.skipTest(cache.last_error)
        self.assertEqual(cache.reclaim(5 * MiB), 3 * MiB)
        cache.set_retention(4 * MiB)
        self.assertEqual(cache.reclaim(5 * MiB), 3 * MiB, "A larger history cannot restore evicted bytes")
        cache.set_retention(0)
        self.assertEqual(cache.reclaim(None), 3 * MiB, "No readers is not permission to discard unread bytes")
        self.assertEqual(cache.reclaim(5 * MiB), 5 * MiB)
        after = self.path.read_bytes()
        self.assertEqual(after[:MiB], before[:MiB])
        self.assertEqual(after[MiB:5 * MiB], bytes(4 * MiB))
        self.assertEqual(after[5 * MiB:], before[5 * MiB:])
        self.assertTrue(cache.overlaps_evicted(MiB, 5 * MiB))
        self.assertFalse(cache.overlaps_evicted(5 * MiB, None))
        for invalid in (-1, True, 1.5):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                cache.set_retention(invalid)
        self.assertEqual(cache.retain_bytes, 0)

    @unittest.skipUnless(os.name == "nt", "Requires actual Windows sparse APIs")
    def test_missing_encoder_file_is_enabled_lazily_without_creation(self):
        missing = self.path.with_name("not-created-yet.mkv")
        cache = SparseCache(missing, header_bytes=65536, retain_bytes=65536)
        self.assertEqual(cache.reclaim(10 * MiB), 0)
        self.assertFalse(missing.exists())
        self.assertEqual(cache.allocated_size(), 0)
        missing.write_bytes(b"x" * MiB)
        if not cache.enable():
            self.skipTest(cache.last_error)
        self.assertGreater(cache.reclaim(MiB), 65536)

    @unittest.skipUnless(os.name == "nt", "Requires actual Windows sparse APIs")
    def test_replaced_file_is_never_reclaimed(self):
        cache = SparseCache(self.path, header_bytes=65536, retain_bytes=65536)
        if not cache.supported:
            self.skipTest(cache.last_error)
        old = self.path.with_name("original-synthetic.bin")
        self.path.replace(old)
        replacement = b"replacement" * 100000
        self.path.write_bytes(replacement)
        self.assertEqual(cache.reclaim(len(replacement)), 0)
        self.assertEqual(self.path.read_bytes(), replacement)
        self.assertFalse(cache.supported)
        self.assertIn("identity changed", cache.last_error)

    @unittest.skipUnless(os.name == "nt", "Requires actual Windows sparse APIs")
    def test_reclamation_offsets_above_four_gib_are_not_truncated(self):
        cache = SparseCache(self.path, header_bytes=65536, retain_bytes=65536)
        if not cache.supported:
            self.skipTest(cache.last_error)
        boundary = 4 * 1024**3 + 2 * MiB
        marker = b"unread data beyond the 32-bit offset boundary"
        with self.path.open("r+b") as stream:
            stream.seek(boundary + MiB)
            stream.write(marker)
        self.assertEqual(cache.reclaim(boundary + cache.retain_bytes), boundary)
        self.assertEqual(self.path.stat().st_size, boundary + MiB + len(marker))
        with self.path.open("rb") as stream:
            self.assertEqual(stream.read(65536), self.pattern[:65536])
            stream.seek(boundary - 65536)
            self.assertEqual(stream.read(65536), bytes(65536))
            stream.seek(boundary + MiB)
            self.assertEqual(stream.read(len(marker)), marker)
        self.assertLess(cache.allocated_size(), 16 * MiB)


if __name__ == "__main__":
    unittest.main()
