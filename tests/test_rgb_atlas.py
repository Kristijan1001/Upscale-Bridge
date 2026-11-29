from array import array
import unittest

from pc.rgb_atlas import pack_gbrp10le, unpack_gbrp10le


class RGBAtlasTests(unittest.TestCase):
    def test_all_codes_in_all_planes_are_reversible(self):
        width, height = 64, 32
        count = width*height
        samples = array("H", ((index*7 + plane*113) % 1024 for plane in range(3) for index in range(count)))
        source = samples.tobytes()
        encoded = pack_gbrp10le(source, width, height)
        self.assertEqual(unpack_gbrp10le(encoded, width, height), source)
        atlas = array("H")
        atlas.frombytes(encoded)
        self.assertTrue(all(value == 512 for value in atlas[4*count:]))
        for y in range(height):
            self.assertTrue(all(value == 0 for value in atlas[(height+y)*2*width+width:(height+y+1)*2*width]))

    def test_out_of_range_shader_values_are_rejected(self):
        with self.assertRaises(ValueError):
            pack_gbrp10le(array("H", [1024,0,0]).tobytes(),1,1)


if __name__ == "__main__":
    unittest.main()
