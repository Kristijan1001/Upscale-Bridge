"""Failed desktop starts must release their listener and remain visible."""
import logging
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import desktop


class Value:
    def __init__(self):
        self.value = ""

    def set(self, value):
        self.value = value

    def get(self):
        return self.value


def window(config):
    result = desktop.BridgeWindow.__new__(desktop.BridgeWindow)
    result.config = config
    result.server = None
    result.http_thread = None
    result.log_handler = None
    result.stopping = False
    result.status = Value()
    result.error = Value()
    result.preset_count = Value()
    result.address = Value()
    return result


class DesktopStartupTests(unittest.TestCase):
    def test_healthy_start_uses_engine_online_status(self):
        base = Path(__file__).resolve().parents[1] / ".private" / "test-temp"
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as temporary:
            instance = window(SimpleNamespace(private_dir=temporary, port=8765))
            instance.refresh = Mock()
            server = Mock()
            server.manager.profiles.return_value = []
            with patch("desktop.create_server", return_value=server), patch("desktop.threading.Thread") as thread:
                thread.return_value.is_alive.return_value = True
                instance.start()
            self.assertEqual(instance.status.value, "Engine Online")
            self.assertEqual(instance.error.value, "")
            instance.refresh.assert_called_once()
            instance._stop_server()

    def test_invalid_config_is_visible_in_pythonw_launcher(self):
        root = Mock()
        with patch("sys.argv", ["desktop.py", "--config", "missing.json"]), patch("desktop.tk.Tk", return_value=root), patch("desktop.load_config", side_effect=ValueError("Invalid configuration")), patch("desktop.messagebox.showerror") as showerror:
            self.assertEqual(desktop.main(), 1)
        showerror.assert_called_once()
        self.assertIn("Invalid configuration", showerror.call_args.args[1])
        root.destroy.assert_called_once()
        root.mainloop.assert_not_called()

    def test_start_failure_releases_listener_before_http_thread_exists(self):
        base = Path(__file__).resolve().parents[1] / ".private" / "test-temp"
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as temporary:
            instance = window(SimpleNamespace(private_dir=temporary, port=8765))
            server = Mock()
            server.manager.profiles.side_effect = ValueError("Invalid installed profiles")
            with patch("desktop.create_server", return_value=server):
                instance.start()
            self.assertEqual(instance.status.value, "Engine could not start")
            server.server_close.assert_called_once()
            server.shutdown.assert_not_called()
            self.assertIsNone(instance.server)
            self.assertIsNone(instance.log_handler)

    def test_close_finishes_even_when_shutdown_raises(self):
        instance = window(SimpleNamespace())
        server = Mock()
        server.shutdown.side_effect = OSError("Shutdown failed")
        instance.server = server
        instance.http_thread = SimpleNamespace(is_alive=lambda: True)
        destroyed = threading.Event()
        timers = []

        def schedule(_, callback):
            timer = threading.Timer(.01, callback)
            timer.daemon = True
            timers.append(timer)
            timer.start()

        instance.root = SimpleNamespace(after=schedule, destroy=destroyed.set)
        with self.assertLogs("jellyfin_upscale_bridge", logging.ERROR):
            instance.close()
            self.assertTrue(destroyed.wait(2), "The window must finish closing after a shutdown failure")
        for timer in timers:
            timer.join(timeout=1)
        server.server_close.assert_called_once()
        self.assertIsNone(instance.server)


class DesktopErrorPresentationTests(unittest.TestCase):
    def test_absent_wire_values_do_not_hide_an_actual_worker_failure(self):
        for value in (None, "", "  ", "None", " none ", "NULL", " null "):
            with self.subTest(value=value):
                self.assertEqual(desktop.display_error(value), "")
                self.assertEqual(desktop.display_error(value, "Audio worker failed"), "Audio worker failed")
        self.assertEqual(desktop.display_error("NoneType has no attribute read"), "NoneType has no attribute read")
        self.assertEqual(desktop.display_error(ValueError("Invalid model")), "Invalid model")

    def test_false_none_warning_is_removed_and_online_badge_restored(self):
        instance = window(SimpleNamespace())
        instance.error.set("None")
        instance.error_summary = Value()
        instance.error_surface = Mock()
        instance.status_badge = Mock()
        instance._error_identity = "None"
        instance._dismissed_error = None
        instance.server = Mock()
        instance.http_thread = SimpleNamespace(is_alive=lambda: True)
        instance._sync_error()
        self.assertEqual(instance.error.value, "")
        instance.error_surface.pack_forget.assert_called_once()
        instance.error_surface.pack.assert_not_called()
        self.assertIs(instance.status_badge.configure.call_args.kwargs["textvariable"], instance.status)
        self.assertEqual(instance.status_badge.configure.call_args.kwargs["fg"], desktop.GREEN)

    def test_dismissed_real_error_stays_dismissed_until_error_changes(self):
        instance = window(SimpleNamespace())
        instance.error.set("Decoder failed")
        instance.error_summary = Value()
        instance.error_surface = Mock()
        instance.pages = Mock()
        instance._error_identity = ""
        instance._dismissed_error = None
        instance._sync_error()
        instance.error_surface.pack.assert_called_once()
        instance._dismiss_error()
        instance.error_surface.reset_mock()
        instance._sync_error()
        instance.error_surface.pack.assert_not_called()
        instance.error_surface.pack_forget.assert_called_once()
        instance.error.set("Source disconnected")
        instance._sync_error()
        self.assertEqual(instance.error_summary.value, "Source disconnected")
        instance.error_surface.pack.assert_called_once()

    def test_absent_error_cannot_open_empty_engine_details(self):
        instance = window(SimpleNamespace())
        for value in ("", "None", "null"):
            with self.subTest(value=value), patch("desktop.tk.Toplevel") as dialog:
                instance.error.set(value)
                instance._show_error_details()
                dialog.assert_not_called()


class DesktopCatalogCountTests(unittest.TestCase):
    def test_aliases_and_quality_variants_count_once_without_diagnostics_or_setup_cards(self):
        profiles = [
            {"id": "general-hq", "baseId": "general"},
            {"id": "general-rgb", "baseId": "general"},
            {"id": "legacy-general-hq", "baseId": "general"},
            {"id": "general-missing-alias", "baseId": "general", "available": False},
            {"id": "shader-hq"}, {"id": "shader-rgb"},
            {"id": "reference-hq", "diagnostic": True},
            {"id": "reference-rgb", "diagnostic": True},
            {"id": "hdr-hq", "baseId": "hdr", "available": False},
            {"id": "hdr-rgb", "baseId": "hdr", "available": False},
            {"id": ""},
        ]
        summary = desktop.preset_catalog_summary(profiles)
        self.assertEqual(summary, {"available": {"general", "shader"},
                                   "diagnostic": {"reference"}, "unavailable": {"hdr"}})
        self.assertEqual(len(profiles), 11, "Counting must not remove catalog choices")


class DesktopBufferSettingsTests(unittest.TestCase):
    def settings_window(self):
        instance = window(SimpleNamespace(render_ahead_seconds=16, playback_cache_seconds=160, cache_retain_bytes=64 * 1024**2))
        instance.render_reserve = Value()
        instance.playback_reserve = Value()
        instance.render_reserve.set("24")
        instance.playback_reserve.set("200")
        instance.processed_cache_history = Value()
        instance.processed_cache_history.set("256")
        instance.buffer_settings_feedback = Value()
        instance.buffer_settings_feedback_label = Mock()
        instance.server = Mock()
        return instance

    def test_settings_save_updates_live_engine_without_restart(self):
        instance = self.settings_window()
        def apply(render, playback, history):
            instance.config.render_ahead_seconds = render
            instance.config.playback_cache_seconds = playback
            instance.config.cache_retain_bytes = int(history * 1024**2)
        instance.server.manager.set_buffer_settings.side_effect = apply
        instance._save_buffer_settings()
        instance.server.manager.set_buffer_settings.assert_called_once_with(24, 200, 256)
        self.assertEqual((instance.render_reserve.value, instance.playback_reserve.value), ("24", "200"))
        self.assertEqual(instance.processed_cache_history.value, "256")
        self.assertIn("current playback", instance.buffer_settings_feedback.value)
        instance.server.shutdown.assert_not_called()

    def test_invalid_input_stays_in_settings_and_does_not_change_engine(self):
        instance = self.settings_window()
        instance.render_reserve.set("sixteen")
        instance._save_buffer_settings()
        instance.server.manager.set_buffer_settings.assert_not_called()
        self.assertIn("seconds", instance.buffer_settings_feedback.value)
        self.assertEqual(instance.error.value, "")
        instance.render_reserve.set("24")
        instance.server.manager.set_buffer_settings.side_effect = ValueError("playback_cache_seconds must be between 5 and 600")
        instance._save_buffer_settings()
        self.assertIn("Tablet playback cache limit", instance.buffer_settings_feedback.value)
        self.assertEqual(instance.error.value, "")


if __name__ == "__main__":
    unittest.main()
