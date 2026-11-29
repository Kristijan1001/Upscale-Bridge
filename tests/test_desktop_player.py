import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pc"))
import desktop_player


class DesktopPlayerTests(unittest.TestCase):
    def test_selected_tracks_map_to_source_stream_indices(self):
        tracks = [{"type": "video", "selected": True, "ff-index": 0},
                  {"type": "audio", "selected": False, "ff-index": 1},
                  {"type": "audio", "selected": True, "ff-index": 2},
                  {"type": "sub", "selected": True, "ff-index": 5, "external": True}]
        self.assertEqual(desktop_player._selected_ff_index(tracks, "audio"), 2)
        self.assertIsNone(desktop_player._selected_ff_index(tracks, "sub"))  # external: PC default
        self.assertEqual(desktop_player._selected_ff_index(tracks[:2], "audio"), -1)  # none selected: off
        self.assertEqual(desktop_player._selected_ff_index([], "sub"), -1)

    def test_only_well_formed_pipe_registrations_are_used(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "jub-desktop-mpv-1.json").write_text(json.dumps({"pid": 1, "ipc": r"\\.\pipe\jub-mpv-1"}))
            (root / "jub-desktop-mpv-2.json").write_text(json.dumps({"pid": 2, "ipc": r"C:\Windows\file"}))
            (root / "jub-desktop-mpv-3.json").write_text("{not json")
            (root / "other-4.json").write_text(json.dumps({"pid": 4, "ipc": r"\\.\pipe\x"}))
            rows = desktop_player._registrations(root)
        self.assertEqual([(row["pid"], row["ipc"]) for row in rows], [(1, r"\\.\pipe\jub-mpv-1")])


if __name__ == "__main__":
    unittest.main()
