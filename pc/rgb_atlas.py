"""Reversible RGB10 transport in HEVC Main10's luma plane.

Carrier layout: R | G / B | zero. Chroma is constant neutral. RGB samples are
copied, never passed through a color matrix or chroma subsampling operation.
The client must reconstruct from the raw LUMA texture with the matching hook.
"""
from array import array
import sys

VIDEO_FORMAT = "hevc-main10-lossless-rgb-atlas-v1"


def gpu_filter(width, height, escaped_shader_path):
    """Pack an RGB10 Vulkan frame; output remains a P010 Vulkan frame."""
    return (
        f"libplacebo=w={2*width}:h={2*height}:format=gray10le:colorspace=bt709:range=full:"
        "color_primaries=bt709:color_trc=bt709:dithering=none:"
        "upscaler=bilinear:downscaler=bilinear:sigmoid=false:disable_linear=true:"
        "extra_opts=plane_downscaler=bilinear:custom_shader_path='" + escaped_shader_path + "'"
    )


def attach_chroma(input_label, output_label, width, height, prefix="gpuatlas"):
    """Attach constant neutral UV to a GPU-packed Y plane, without RGB copies."""
    return (
        f"[{input_label}]split=2[{prefix}y][{prefix}uv0];"
        f"[{prefix}uv0]crop={width}:{height}:0:0,lut=y=512[{prefix}uv];"
        f"[{prefix}y][{prefix}uv]mergeplanes=map0s=0:map0p=0:map1s=1:map1p=0:"
        f"map2s=1:map2p=0:format=yuv420p10le[{output_label}]"
    )


def filter_graph(input_label="rendered", output_label="atlas", prefix="rgbatlas"):
    p = prefix
    return (
        f"[{input_label}]extractplanes=r+g+b[{p}r][{p}g][{p}b0];"
        f"[{p}b0]split=3[{p}b][{p}zero0][{p}uv0];"
        f"[{p}zero0]lut=y=0[{p}zero];"
        f"[{p}uv0]lut=y=512,split=2[{p}u][{p}v];"
        f"[{p}r][{p}g]hstack=inputs=2[{p}top];"
        f"[{p}b][{p}zero]hstack=inputs=2[{p}bottom];"
        f"[{p}top][{p}bottom]vstack=inputs=2[{p}y];"
        f"[{p}y][{p}u][{p}v]mergeplanes=map0s=0:map0p=0:map1s=1:map1p=0:map2s=2:map2p=0:format=yuv420p10le,"
        f"setparams=range=full:color_primaries=bt709:color_trc=bt709:colorspace=bt709[{output_label}]"
    )


def _samples(data):
    values = array("H")
    values.frombytes(data)
    if sys.byteorder != "little":
        values.byteswap()
    return values


def _bytes(values):
    if sys.byteorder == "little":
        return values.tobytes()
    copy = array("H", values)
    copy.byteswap()
    return copy.tobytes()


def pack_gbrp10le(data, width, height):
    n = width * height
    samples = _samples(data)
    if len(samples) != 3 * n or any(value > 1023 for value in samples):
        raise ValueError("Expected valid, tightly packed 10-bit GBR planes")
    green, blue, red = samples[:n], samples[n:2*n], samples[2*n:]
    out = array("H")
    for y in range(height):
        out.extend(red[y*width:(y+1)*width])
        out.extend(green[y*width:(y+1)*width])
    zero = array("H", [0]) * width
    for y in range(height):
        out.extend(blue[y*width:(y+1)*width])
        out.extend(zero)
    out.extend(array("H", [512]) * (2*n))
    return _bytes(out)


def unpack_gbrp10le(data, width, height):
    n = width * height
    samples = _samples(data)
    if len(samples) != 6*n:
        raise ValueError("Unexpected atlas plane sizes")
    red, green, blue = array("H"), array("H"), array("H")
    stride = 2*width
    for y in range(height):
        at = y*stride
        red.extend(samples[at:at+width])
        green.extend(samples[at+width:at+stride])
        at = (height+y)*stride
        blue.extend(samples[at:at+width])
    return _bytes(green+blue+red)
