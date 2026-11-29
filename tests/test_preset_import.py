import tempfile
import unittest
from pathlib import Path

from pc.preset_import import import_presets
from pc.profiles import list_profiles, resolve_profile


class PresetImportTests(unittest.TestCase):
    def test_default_uses_exact_general_menu_chain_and_groups_legacy_ids(self):
        test_root = Path(__file__).resolve().parents[1] / ".private" / "test-temp"
        test_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=test_root) as directory:
            config = Path(directory) / "portable_config"
            (config / "vs").mkdir(parents=True)
            (config / "shaders").mkdir()
            for file in ("vs/one.vpy", "vs/two.vpy", "shaders/one.glsl", "shaders/two.glsl"):
                (config / file).write_text("fixture")
            title = "GENERAL 1080p ESRGANv2 x2 + Anime4K AIO"
            (config / "input_uosc.conf").write_text(
                'F1 vf toggle vapoursynth="~~/vs/two.vpy"; vf toggle vapoursynth="~~/vs/one.vpy"; '
                'change-list glsl-shaders toggle "~~/shaders/two.glsl"; '
                'change-list glsl-shaders toggle "~~/shaders/one.glsl" #! Combined > ' + title + '\n',
                encoding="utf-8")
            settings = {"mpv_root": directory}
            rows = list_profiles(settings)
            default = resolve_profile(settings, None)
            self.assertEqual(default["id"], "general-hq")
            self.assertEqual(default["presetName"], title)
            self.assertEqual(default["name"], title + " · High quality HEVC")
            self.assertEqual(default["quality"], "high")
            self.assertFalse(default["rgb"])
            self.assertEqual(default["videoFormat"], "hevc-main10-high-quality-yuv420")
            self.assertEqual(default["vs_scripts"], ["portable_config/vs/two.vpy", "portable_config/vs/one.vpy"])
            self.assertEqual(default["shaders"], ["portable_config/shaders/two.glsl", "portable_config/shaders/one.glsl"])
            self.assertEqual(default["sourceLine"], 1)
            self.assertTrue(default["available"])
            self.assertEqual(sum(row["default"] for row in rows), 1)
            imported = [row for row in rows if row["id"].startswith("playkit-")]
            self.assertEqual(len(imported), 3)
            self.assertTrue(all(row["baseId"] == "general" for row in imported))
            self.assertEqual(resolve_profile(settings, imported[0]["id"])["vs_scripts"], default["vs_scripts"])
            strict = resolve_profile(settings, "general-rgb")
            self.assertTrue(strict["rgb"])
            self.assertEqual(strict["quality"], "strict-rgb")
            self.assertEqual(strict["vs_scripts"], default["vs_scripts"])
            self.assertFalse(strict["default"])

    def test_order_and_unsupported_filter_are_not_silently_changed(self):
        test_root = Path(__file__).resolve().parents[1] / ".private" / "test-temp"
        test_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=test_root) as directory:
            root = Path(directory)
            root.resolve().relative_to(test_root.resolve())
            config = root / "portable_config"
            (config / "vs").mkdir(parents=True)
            (config / "shaders").mkdir()
            for file in ("vs/one.vpy", "vs/two.vpy", "shaders/one.glsl", "shaders/two.glsl"):
                (config / file).write_text("fixture")
            (config / "input_uosc.conf").write_text(
                'F1 vf toggle vapoursynth="~~/vs/two.vpy"; vf toggle vapoursynth="~~/vs/one.vpy"; '
                'change-list glsl-shaders toggle "~~/shaders/two.glsl"; change-list glsl-shaders toggle "~~/shaders/one.glsl" #! Combined > Full chain\n'
                'F2 vf toggle d3d11vpp=nvidia-true-hdr #! NVIDIA > RTX HDR\n'
                'F3 vf toggle vapoursynth="~~/../../outside.vpy" #! Super Resolution > Unsafe\n'
                '# F4 vf toggle vapoursynth="~~/vs/one.vpy" #! Combined > Disabled\n', encoding="utf-8")
            rows = import_presets({"mpv_root": directory})
            self.assertEqual(len(rows), 6)
            first = rows[0]
            self.assertEqual(first["vs_scripts"], ["portable_config/vs/two.vpy", "portable_config/vs/one.vpy"])
            self.assertEqual(first["shaders"], ["portable_config/shaders/two.glsl", "portable_config/shaders/one.glsl"])
            self.assertTrue(first["available"])
            self.assertFalse(rows[2]["available"])
            self.assertIn("D3D11", rows[2]["unavailableReason"])
            self.assertFalse(rows[4]["available"])
            self.assertIn("outside", rows[4]["unavailableReason"])


if __name__ == "__main__":
    unittest.main()
