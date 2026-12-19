"""LSFG 3.1 and LSFG 4 entries, and telling which one a Lossless.dll holds."""
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pc"))
import profiles  # noqa: E402


def fake_dll(ids):
    """A PE32+ file with nothing but numbered RT_RCDATA entries."""
    table = b"".join(struct.pack("<II", ident, 0) for ident in ids)
    kinds = struct.pack("<IIHHHH", 0, 0, 0, 0, 0, 1) + struct.pack("<II", 10, 0x80000018)
    names = struct.pack("<IIHHHH", 0, 0, 0, 0, 0, len(ids)) + table
    resources = kinds + names
    optional = bytearray(240)
    struct.pack_into("<H", optional, 0, 0x20B)
    struct.pack_into("<II", optional, 128, 0x1000, len(resources))
    section = struct.pack("<8sIIIIIIHHI", b".rsrc", len(resources), 0x1000, len(resources), 0x200, 0, 0, 0, 0, 0)
    header = bytearray(0x200)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 0x3C, 0x40)
    head = b"PE\0\0" + struct.pack("<HHIIIHH", 0x8664, 1, 0, 0, 0, len(optional), 0) + bytes(optional) + section
    header[0x40:0x40 + len(head)] = head
    return bytes(header) + resources


class LsfgVersions(unittest.TestCase):
    def catalog(self, ids):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        module = folder / profiles._LSFG_MODULE
        module.mkdir(parents=True)
        for name in profiles._LSFG_FILES:
            (module / name).write_bytes(b"")
        (folder / "Lossless.dll").write_bytes(fake_dll(ids))
        config = {"mpv_root": str(folder), "lsfg_dll_path": str(folder / "Lossless.dll")}
        return {row["id"]: row for row in profiles.list_profiles(config) if row.get("lsfg")}, config

    def test_both_versions_are_offered(self):
        rows, _ = self.catalog([255, 404])
        self.assertTrue(rows["lsfg4-x2-hq"]["available"] and rows["lsfg-x2-hq"]["available"])
        self.assertEqual(rows["lsfg4-x3-hq"]["presetName"], "LSFG 4 x3")
        self.assertEqual(rows["lsfg4-x3-hq"]["lsfg"], {"multiplier": 3, "version": "4"})
        # Stored selections and cached sessions of 3.1 must not change identity.
        self.assertEqual(rows["lsfg-x3-hq"]["lsfg"], {"multiplier": 3})

    def test_an_older_lossless_scaling_only_offers_3_1(self):
        rows, _ = self.catalog([255, 403])
        self.assertTrue(rows["lsfg-x2-hq"]["available"])
        self.assertFalse(rows["lsfg4-x2-hq"]["available"])
        self.assertIn("3.3", rows["lsfg4-x2-hq"]["unavailableReason"])

    def test_damaged_files_are_not_lsfg_4(self):
        whole = fake_dll([404])
        for size in (0, 1, 70, 300, len(whole) - 4):
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "Lossless.dll"
                path.write_bytes(whole[:size])
                self.assertFalse(profiles._has_lsfg4(path), size)

    def test_versions_cannot_be_combined(self):
        _, config = self.catalog([404])
        with patch.object(profiles, "_rgb_metadata", return_value={}):
            composed = profiles.compose_profiles(config, ["lsfg4-x2-hq"], "high")
            self.assertEqual(composed["compositionStages"][-1]["name"], "LSFG 4 x2")
            with self.assertRaises(ValueError):
                profiles.compose_profiles(config, ["lsfg4-x2-hq", "lsfg-x2-hq"], "high")


if __name__ == "__main__":
    unittest.main()
