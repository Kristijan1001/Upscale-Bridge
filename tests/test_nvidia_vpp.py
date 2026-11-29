import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from pc.nvidia_vpp import VSR_FILTER, export_command, resolve_filters
from pc.preset_import import import_presets


class NvidiaVppTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1] / ".private" / "test-temp"
        root.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.helper = self.root / "vpp-export.exe"
        self.helper.write_bytes(b"fixture")
        self.config = {"mpv_root": str(self.root), "nvidia_vpp_path": str(self.helper)}
        self.ready = patch("pc.nvidia_vpp.VSR_WORKER_VALIDATED", True)
        self.ready.start()
        self.addCleanup(self.ready.stop)

    def test_only_supported_vsr_recipe_is_enabled(self):
        stage, problems = resolve_filters([VSR_FILTER], self.config)
        self.assertFalse(problems)
        self.assertEqual(stage["scale"], 2)
        self.assertEqual(stage["outputFormat"], "x2bgr10le")
        self.helper.unlink()
        self.assertTrue(resolve_filters([VSR_FILTER], self.config)[1])
        self.assertIsNone(resolve_filters(["d3d11vpp=nvidia-true-hdr"], self.config)[0])
        self.assertTrue(resolve_filters([VSR_FILTER, "deband"], self.config)[1])

    def test_available_helper_cannot_enable_an_unvalidated_worker(self):
        with patch("pc.nvidia_vpp.VSR_WORKER_VALIDATED", False):
            self.assertTrue(resolve_filters([VSR_FILTER], self.config)[1])

    def test_preserves_intermediate_scale_and_fractional_rate(self):
        stage, _ = resolve_filters([VSR_FILTER], self.config)
        command = export_command(self.config, stage, 1920, 1080, "24000/1001")
        self.assertEqual(command[command.index("--out-width") + 1], "3840")
        self.assertEqual(command[command.index("--out-height") + 1], "2160")
        self.assertEqual(command[command.index("--fps") + 1], "24000/1001")
        with self.assertRaises(ValueError):
            export_command(self.config, stage, 7680, 4320, 24)

    def test_import_refuses_to_reorder_vsr_and_vapoursynth(self):
        portable = self.root / "portable_config"
        (portable / "vs").mkdir(parents=True)
        (portable / "vs" / "one.vpy").write_text("fixture")
        (portable / "input_uosc.conf").write_text(
            'F1 vf toggle vapoursynth="~~/vs/one.vpy"; vf toggle ' + VSR_FILTER + ' #! Combined > Correct\n'
            'F2 vf toggle ' + VSR_FILTER + '; vf toggle vapoursynth="~~/vs/one.vpy" #! Combined > Reordered\n', encoding="utf-8")
        rows = import_presets(self.config)
        self.assertTrue(rows[0]["available"])
        self.assertEqual(rows[0]["desktopStage"]["scale"], 2)
        self.assertFalse(rows[2]["available"])
        self.assertIn("ordering", rows[2]["unavailableReason"])


if __name__ == "__main__":
    unittest.main()
