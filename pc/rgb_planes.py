"""Compact reversible RGB10 transport using every HEVC Main10 plane sample.

For logical W x H RGB, the carrier is 2W x H yuv420p10le. Y holds R|G;
U holds B's upper H/2 rows and V holds its lower H/2 rows. No color matrix,
chroma filtering or quantization is applied. The player must unpack raw planes.
"""
from array import array
import sys

VIDEO_FORMAT = "hevc-main10-lossless-rgb-planes-v2"


def filter_graph(input_label="rendered", output_label="encoded", prefix="rgbplanes"):
    p = prefix
    return (
        f"[{input_label}]extractplanes=r+g+b[{p}r][{p}g][{p}b];"
        f"[{p}r][{p}g]hstack=inputs=2[{p}y];"
        f"[{p}b]split=2[{p}b0][{p}b1];"
        f"[{p}b0]crop=iw:ih/2:0:0[{p}u];"
        f"[{p}b1]crop=iw:ih/2:0:ih/2[{p}v];"
        f"[{p}y][{p}u][{p}v]mergeplanes=map0s=0:map0p=0:map1s=1:map1p=0:map2s=2:map2p=0:format=yuv420p10le,"
        f"setparams=range=full:color_primaries=bt709:color_trc=bt709:colorspace=bt709,setsar=1/2[{output_label}]"
    )


def _samples(data):
    result = array("H")
    result.frombytes(data)
    if sys.byteorder != "little":
        result.byteswap()
    return result


def _bytes(values):
    if sys.byteorder == "little":
        return values.tobytes()
    copy = array("H", values)
    copy.byteswap()
    return copy.tobytes()


def _dimensions(width, height):
    if width <= 0 or height <= 0 or height % 2:
        raise ValueError("Compact RGB transport requires positive dimensions and even height")
    return width * height


def pack_gbrp10le(data, width, height):
    n = _dimensions(width, height)
    source = _samples(data)
    if len(source) != 3*n or any(value > 1023 for value in source):
        raise ValueError("Expected valid, tightly packed 10-bit GBR planes")
    green, blue, red = source[:n], source[n:2*n], source[2*n:]
    out = array("H")
    for y in range(height):
        out.extend(red[y*width:(y+1)*width])
        out.extend(green[y*width:(y+1)*width])
    out.extend(blue)
    return _bytes(out)


def unpack_gbrp10le(data, width, height):
    n = _dimensions(width, height)
    source = _samples(data)
    if len(source) != 3*n:
        raise ValueError("Unexpected compact RGB carrier plane sizes")
    red, green = array("H"), array("H")
    stride = 2*width
    for y in range(height):
        start = y*stride
        red.extend(source[start:start+width])
        green.extend(source[start+width:start+stride])
    blue = source[2*n:]
    return _bytes(green+blue+red)
