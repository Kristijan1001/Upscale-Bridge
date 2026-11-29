"""Exercise the actual patched C copy function with padded/cropped CPU buffers."""
import ctypes as ct
from pathlib import Path
import os
import subprocess

ROOT = Path(__file__).resolve().parent
WORK = ROOT / ".private/copy-test"
WORK.mkdir(parents=True, exist_ok=True)
source = (ROOT / "FFmpeg-094a2f8a2a/libavcodec/mediacodec_sw_buffer.c").read_text()
start = source.index("int ff_mediacodec_sw_buffer_copy_p010(")
end = source.index("\n}\n", start) + 3
body = source[start:end]
preamble = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <errno.h>
#define FFALIGN(x,a) (((x)+(a)-1)&~((a)-1))
#define AVERROR(e) (-(e))
#define AVERROR_INVALIDDATA (-1094995529)
typedef struct { int width,height; } AVCodecContext;
typedef struct { int stride,slice_height,crop_left,crop_top; } MediaCodecDecContext;
typedef struct { int offset; } FFAMediaCodecBufferInfo;
typedef struct { uint8_t *data[8]; int linesize[8]; } AVFrame;
"""
(WORK / "copy.c").write_text(preamble + "\n__declspec(dllexport) " + body)
zig = Path(r"C:\Tools\zig\zig.exe")
env = dict(os.environ, ZIG_GLOBAL_CACHE_DIR=str(ROOT / ".private/zig-global"), ZIG_LOCAL_CACHE_DIR=str(ROOT / ".private/zig-local"), TEMP=str(WORK), TMP=str(WORK))
subprocess.run([str(zig), "cc", "-target", "x86_64-windows-gnu", "-std=c17", "-O2", "-shared", str(WORK / "copy.c"), "-o", str(WORK / "copy.dll")], check=True, env=env)

class Codec(ct.Structure):
    _fields_ = [("width",ct.c_int),("height",ct.c_int)]
class Context(ct.Structure):
    _fields_ = [("stride",ct.c_int),("slice_height",ct.c_int),("crop_left",ct.c_int),("crop_top",ct.c_int)]
class Info(ct.Structure):
    _fields_ = [("offset",ct.c_int)]
class Frame(ct.Structure):
    _fields_ = [("data",ct.POINTER(ct.c_uint8)*8),("linesize",ct.c_int*8)]
lib = ct.CDLL(str(WORK / "copy.dll"))
copy = lib.ff_mediacodec_sw_buffer_copy_p010
copy.argtypes = [ct.POINTER(Codec),ct.POINTER(Context),ct.POINTER(ct.c_uint8),ct.c_size_t,ct.POINTER(Info),ct.POINTER(Frame)]
copy.restype = ct.c_int

def fixture(w,h,pitch,slice_height,x,y):
    samples = pitch * (slice_height + (slice_height+1)//2) // 2
    original = b"".join(((i % 1024)<<6).to_bytes(2,"little") for i in range(samples))
    raw = (ct.c_uint8*len(original)).from_buffer_copy(original)
    destination_pitch = ((w+1)//2)*4 + 2
    luma = (ct.c_uint8*(destination_pitch*h+16))(*([0xA5]*(destination_pitch*h+16)))
    chroma_rows = (h+1)//2
    chroma = (ct.c_uint8*(destination_pitch*chroma_rows+16))(*([0xA5]*(destination_pitch*chroma_rows+16)))
    frame = Frame()
    frame.data[0] = ct.cast(ct.byref(luma,8),ct.POINTER(ct.c_uint8)); frame.data[1] = ct.cast(ct.byref(chroma,8),ct.POINTER(ct.c_uint8))
    frame.linesize[0] = frame.linesize[1] = destination_pitch
    return Codec(w,h),Context(pitch,slice_height,x,y),Info(0),raw,frame,luma,chroma,original,destination_pitch

checked = 0
for w,h,pitch,slice_height,x,y in [(4,4,12,6,2,2),(3,3,8,4,0,0),(160,90,336,96,2,2),(320,180,640,180,0,0)]:
    codec,context,info,raw,frame,luma,chroma,original,dst_pitch = fixture(w,h,pitch,slice_height,x,y)
    assert copy(ct.byref(codec),ct.byref(context),raw,len(raw),ct.byref(info),ct.byref(frame)) == 0
    for plane,(buffer,rows,width_bytes,source_start) in enumerate([(luma,h,w*2,y*pitch+x*2),(chroma,(h+1)//2,((w+1)//2)*4,pitch*slice_height+(y//2)*pitch+x*2)]):
        actual = bytes(buffer)
        assert actual[:8] == bytes([0xA5])*8 and actual[-8:] == bytes([0xA5])*8
        for row in range(rows):
            begin = 8+row*dst_pitch
            expected = original[source_start+row*pitch:source_start+row*pitch+width_bytes]
            assert actual[begin:begin+width_bytes] == expected
            assert actual[begin+width_bytes:begin+dst_pitch] == bytes([0xA5])*(dst_pitch-width_bytes)
    assert copy(ct.byref(codec),ct.byref(context),raw,1,ct.byref(info),ct.byref(frame)) < 0
    info.offset = -1
    assert copy(ct.byref(codec),ct.byref(context),raw,len(raw),ct.byref(info),ct.byref(frame)) < 0
    info.offset = 0; context.crop_left = 1
    assert copy(ct.byref(codec),ct.byref(context),raw,len(raw),ct.byref(info),ct.byref(frame)) < 0
    context.crop_left = x; context.crop_top = 1
    assert copy(ct.byref(codec),ct.byref(context),raw,len(raw),ct.byref(info),ct.byref(frame)) < 0
    checked += 1
print(f"Passed {checked} actual-C P010 row/crop fixtures, padding guards and truncated/invalid input checks.")
