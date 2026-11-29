"""Metadata reuse is identity-bound, private, cancelable and never caches failure."""
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock, patch

from pc.source_metadata import SourceMetadataCache, source_identity
from pc.worker import Worker


class SourceMetadataTests(unittest.TestCase):
    def setUp(self):
        self.cache = SourceMetadataCache()
        self.stop = threading.Event()
        self.probe = Mock(return_value={"streams": [{"index": 0, "codec_type": "video"}], "width": 1920})
        self.identity = Mock(return_value=source_identity(1000, '"original"', None))

    def obtain(self, key="private-owner-and-exact-source-digest"):
        return self.cache.get_or_probe(key, self.probe, self.identity, self.stop)

    def test_reuse_requires_matching_current_identity_and_copies_track_metadata(self):
        first, reused = self.obtain()
        self.assertFalse(reused)
        first["streams"][0]["index"] = 99
        second, reused = self.obtain()
        self.assertTrue(reused)
        self.assertEqual(second["streams"][0]["index"], 0)
        second["streams"].clear()
        self.assertEqual(len(self.obtain()[0]["streams"]), 1)
        self.probe.assert_called_once_with()
        self.assertEqual([call.args for call in self.identity.call_args_list], [(False,), (True,), (True,)])

    def test_changed_size_validator_or_exact_source_forces_new_probe(self):
        self.obtain()
        for identity in (source_identity(1001, '"original"', None),
                         source_identity(1001, '"replacement"', None)):
            self.identity.return_value = identity
            self.assertFalse(self.obtain()[1])
        self.assertFalse(self.obtain("different-owner-or-url-or-auth-token")[1])
        self.assertEqual(self.probe.call_count, 4)

    def test_missing_or_weak_only_validator_cannot_reuse_source(self):
        for identity in (source_identity(1000, None, None), source_identity(1000, 'W/"weak"', None),
                         source_identity(None, '"strong"', None)):
            self.assertIsNone(identity)
        self.identity.return_value = None
        self.obtain()
        self.assertFalse(self.obtain()[1])
        self.assertEqual(self.probe.call_count, 2)
        self.assertIsNotNone(source_identity(1000, None, "Thu, 22 Oct 2026 10:00:00 GMT"))

    def test_failed_revalidation_falls_back_to_full_probe(self):
        self.obtain()
        self.identity.side_effect = [OSError("header check failed"), self.identity.return_value]
        self.assertFalse(self.obtain()[1])
        self.assertEqual(self.probe.call_count, 2)

    def test_probe_failures_and_cancellation_never_populate_cache(self):
        self.probe.side_effect = ValueError("invalid source")
        with self.assertRaises(ValueError):
            self.obtain()
        self.probe.side_effect = None
        self.assertFalse(self.obtain()[1])
        self.stop.set()
        with self.assertRaises(InterruptedError):
            self.obtain()
        self.assertEqual(self.probe.call_count, 2)

    def test_cancelled_identity_check_never_starts_a_new_probe(self):
        self.obtain()
        self.identity.side_effect = InterruptedError("generation revoked")
        with self.assertRaises(InterruptedError):
            self.obtain()
        self.probe.assert_called_once_with()

    def test_cache_is_bounded_and_expires(self):
        clock = Mock(return_value=0)
        self.cache = SourceMetadataCache(max_entries=2, ttl_seconds=10, clock=clock)
        for key in ("a", "b", "c", "a"):
            self.assertFalse(self.obtain(key)[1])
        self.assertTrue(self.obtain("a")[1])
        clock.return_value = 11
        self.assertFalse(self.obtain("a")[1])

    def test_worker_provider_is_optional_and_reports_reuse(self):
        config = {"mpv_root": str(Path(__file__).parent)}
        worker = Worker(config, "reference", "http://127.0.0.1/source/private/0", "unused.mkv")
        worker._write_diagnostics = Mock()
        with patch("pc.worker.probe_source", self.probe):
            self.assertEqual(worker._probe_source()["width"], 1920)
        self.assertFalse(worker.status["sourceMetadataReused"])
        config["source_probe_provider"] = Mock(return_value=({"width": 3840}, True))
        with patch("pc.worker.probe_source") as unexpected_probe:
            self.assertEqual(worker._probe_source(), {"width": 3840})
            unexpected_probe.assert_not_called()
        self.assertTrue(worker.status["sourceMetadataReused"])
        self.assertIs(config["source_probe_provider"].call_args.args[1], worker._stop)


if __name__ == "__main__":
    unittest.main()
