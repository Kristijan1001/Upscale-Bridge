from array import array
import unittest

from pc.rgb_planes import pack_gbrp10le, unpack_gbrp10le


class RGBPlanesTests(unittest.TestCase):
    def test_all_codes_and_blue_half_boundary_are_reversible(self):
        width, height = 128, 32
        source = array("H", ((i*7+p*113)%1024 for p in range(3) for i in range(width*height))).tobytes()
        packed = pack_gbrp10le(source, width, height)
        self.assertEqual(len(packed), len(source))
        self.assertEqual(unpack_gbrp10le(packed, width, height), source)

    def test_rejects_truncation_out_of_range_and_odd_height(self):
        with self.assertRaises(ValueError):
            pack_gbrp10le(array("H", [1024]*12).tobytes(), 2, 2)
        with self.assertRaises(ValueError):
            unpack_gbrp10le(b"\x00"*20, 2, 2)
        with self.assertRaises(ValueError):
            pack_gbrp10le(b"\x00"*18, 1, 3)


if __name__ == "__main__":
    unittest.main()
