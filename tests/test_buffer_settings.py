"""Buffer defaults, validated persistence and live control without media/GPU."""
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pc.config import BridgeConfig, load_config, save_buffer_settings
from pc.service import SessionManager


class BufferSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary_base = Path(__file__).resolve().parents[1] / ".private" / "test-temp"
        cls.temporary_base.mkdir(parents=True, exist_ok=True)

    def test_defaults_and_worker_contract(self):
        config = BridgeConfig()
        self.assertEqual((config.render_ahead_seconds, config.playback_cache_seconds), (16, 160))
        self.assertEqual(config.worker_config()["render_ahead_seconds"], 16)
        self.assertEqual(config.paused_buffer_seconds, 2)
        self.assertEqual(config.cache_retain_bytes, 64 * 1024**2)

    def test_ranges_reject_nonfinite_and_boolean_values(self):
        for name, invalid in (("render_ahead_seconds", (True, .24, 121, float("nan"), float("inf"))),
                              ("playback_cache_seconds", (True, 4, 601, float("nan"), float("inf")))):
            for value in invalid:
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    BridgeConfig(**{name: value})
        self.assertEqual(BridgeConfig(render_ahead_seconds=.25, paused_buffer_seconds=0).render_ahead_seconds, .25)
        self.assertEqual(BridgeConfig(playback_cache_seconds=600).playback_cache_seconds, 600)
        for invalid in (True, -1, 4096 * 1024**2 + 1, 1.5, float("nan")):
            with self.subTest(retain_bytes=invalid), self.assertRaises(ValueError):
                BridgeConfig(cache_retain_bytes=invalid)

    def test_custom_config_persists_both_values_and_unrelated_settings(self):
        with tempfile.TemporaryDirectory(dir=self.temporary_base) as temporary:
            path = Path(temporary) / "custom.json"
            path.write_text(json.dumps({"port": 8766, "render_ahead_seconds": 8,
                                        "extra": {"encoder_quality": 18, "render_ahead_seconds": 4,
                                                  "cache_retain_bytes": 1}}))
            config = load_config(path)
            save_buffer_settings(config, 24, 200, 256)
            restored = load_config(path)
            self.assertEqual((restored.render_ahead_seconds, restored.playback_cache_seconds), (24, 200))
            self.assertEqual(restored.port, 8766)
            self.assertEqual(restored.extra, {"encoder_quality": 18})
            self.assertEqual(config.worker_config()["render_ahead_seconds"], 24)
            self.assertEqual(restored.cache_retain_bytes, 256 * 1024**2)
            self.assertEqual(config.worker_config()["cache_retain_bytes"], 256 * 1024**2)
            self.assertFalse(path.with_name("custom.json.partial").exists())
            self.assertNotIn("_loaded_from", json.loads(path.read_text()))

    def test_failed_or_invalid_save_never_changes_running_values(self):
        config = BridgeConfig()
        with patch("pc.config.write_config", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                save_buffer_settings(config, 20, 180, 512)
        self.assertEqual((config.render_ahead_seconds, config.playback_cache_seconds), (16, 160))
        self.assertEqual(config.cache_retain_bytes, 64 * 1024**2)
        with patch("pc.config.write_config") as write:
            with self.assertRaises(ValueError):
                save_buffer_settings(config, 20, -1)
            write.assert_not_called()
        for invalid in (True, -1, 4096.01, float("inf"), float("nan"), "64"):
            with self.subTest(history=invalid), patch("pc.config.write_config") as write:
                with self.assertRaises(ValueError):
                    save_buffer_settings(config, 20, 180, invalid)
                write.assert_not_called()

    def test_manager_updates_existing_worker_and_publishes_tablet_limit(self):
        with tempfile.TemporaryDirectory(dir=self.temporary_base) as temporary:
            path = Path(temporary) / "settings.json"
            config = BridgeConfig()
            config._loaded_from = path
            worker = Mock()
            generation = SimpleNamespace(id="generation", token="capability", start_seconds=7,
                                         worker=worker, cancelled=threading.Event(), cache=Mock(),
                                         reader_lock=threading.RLock(), readers={"fast": 100, "slow": 40})
            session = SimpleNamespace(id="session", title="Episode", profile={"id": "general"},
                                      generation=generation, audio_index=1, subtitle_index=2,
                                      playback_position=17, playback_paused=False, client_buffering=False)
            manager = SessionManager.__new__(SessionManager)
            manager.config = config
            manager.operation = threading.Lock()
            manager.lock = threading.RLock()
            manager.active = session.id
            manager.sessions = {session.id: session}
            manager.public_base = lambda: "http://127.0.0.1:8765"
            manager._worker_status = lambda _: {"state": "running", "subtitleMode": "inline"}
            manager.set_buffer_settings(20, 180, 128)
            worker.set_render_reserve.assert_called_once_with(20)
            worker.stop.assert_not_called()
            self.assertIs(session.generation, generation)
            self.assertEqual(load_config(path).playback_cache_seconds, 180)
            self.assertEqual(load_config(path).cache_retain_bytes, 128 * 1024**2)
            generation.cache.set_retention.assert_called_once_with(128 * 1024**2)
            generation.cache.reclaim.assert_called_once_with(40)
            status = manager.describe(session)
            self.assertEqual((status["renderAheadSeconds"], status["playbackCacheSeconds"]), (20, 180))
            self.assertEqual((status["startSeconds"], status["playbackPositionSeconds"]), (7, 17))

    def test_manager_keeps_unread_data_when_no_reader_exists(self):
        manager = SessionManager.__new__(SessionManager)
        manager.config = BridgeConfig()
        manager.operation, manager.lock = threading.Lock(), threading.RLock()
        generation = SimpleNamespace(worker=None, cancelled=threading.Event(), cache=Mock(),
                                     reader_lock=threading.RLock(), readers={})
        manager.active = "session"
        manager.sessions = {"session": SimpleNamespace(generation=generation)}
        with patch("pc.config.write_config"):
            manager.set_buffer_settings(16, 160, 0)
        generation.cache.set_retention.assert_called_once_with(0)
        generation.cache.reclaim.assert_called_once_with(None)


if __name__ == "__main__":
    unittest.main()
