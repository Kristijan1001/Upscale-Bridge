"""LSFG 3.1 / LSFG 4 video-frame interpolation for the existing PlayKit VapourSynth runtime.

The native backend reads shaders from the user's installed Lossless.dll in memory.
No desktop capture, swapchain hook, subtitle interpolation, or proprietary assets.
"""
from __future__ import annotations

import ctypes as C
import os
import threading
from collections import OrderedDict
from fractions import Fraction
from pathlib import Path

import vapoursynth as vs


class _Timings(C.Structure):
    _fields_ = [(name, C.c_uint64) for name in (
        "pairs", "resets", "warmup_frames", "pack_ns", "upload_ns",
        "generate_ns", "readback_ns", "unpack_ns", "warmup_ns")]
    _fields_ += [("upload_memory_flags", C.c_uint32), ("readback_memory_flags", C.c_uint32)]


class _Host:
    def __init__(self, width, height, multiplier, dll_path, flow, performance, version="3.1"):
        self.version = version
        self.library = C.CDLL(str(Path(__file__).with_name("jub_lsfg_host.dll")))
        p, strides = C.POINTER(C.c_void_p), C.POINTER(C.c_ssize_t)
        self.library.lsfg_host_create.argtypes = [C.c_char_p, C.c_int, C.c_int, C.c_int,
                                                  C.c_float, C.c_int, C.c_int,
                                                  C.c_char_p, C.c_size_t]
        self.library.lsfg_host_create.restype = C.c_void_p
        self.library.lsfg_host_process_planar.argtypes = [C.c_void_p, p, strides, p, strides,
                                                          p, strides, C.c_char_p, C.c_size_t]
        self.library.lsfg_host_process_planar.restype = C.c_int
        # ABI 2: sequential pairs reuse the previous frame already on the GPU.
        self._sequential = getattr(self.library, "lsfg_host_process_planar_sequential", None)
        if self._sequential:
            self._sequential.argtypes = [C.c_void_p, p, strides, p, strides, C.c_int,
                                         p, strides, C.c_char_p, C.c_size_t]
            self._sequential.restype = C.c_int
        self.library.lsfg_host_reset.argtypes = [C.c_void_p, C.c_char_p, C.c_size_t]
        self.library.lsfg_host_reset.restype = C.c_int
        self.library.lsfg_host_destroy.argtypes = [C.c_void_p]
        self.library.lsfg_host_destroy.restype = None
        self._get_timings = getattr(self.library, "lsfg_host_get_timings", None)
        if self._get_timings:
            self._get_timings.argtypes = [C.c_void_p, C.POINTER(_Timings), C.c_size_t]
            self._get_timings.restype = C.c_int
        self.error = C.create_string_buffer(4096)
        if version == "3.1":
            self.context = self.library.lsfg_host_create(os.fsencode(dll_path), width, height,
                                                         multiplier, flow, int(performance), 1,
                                                         self.error, len(self.error))
        else:
            create = getattr(self.library, "lsfg_host_create_algorithm", None)  # ABI 3
            if create is None:
                raise vs.Error("LSFG 4: jub_lsfg_host.dll is too old, update it together with this script")
            create.argtypes = [C.c_char_p, C.c_int, C.c_int, C.c_int, C.c_float, C.c_int, C.c_int,
                               C.c_int, C.c_char_p, C.c_size_t]
            create.restype = C.c_void_p
            self.context = create(os.fsencode(dll_path), width, height, multiplier, flow,
                                  int(performance), 1, 1, self.error, len(self.error))
        if not self.context:
            self._raise()

    def _raise(self):
        raise vs.Error(f"LSFG {self.version}: " + self.error.value.decode("utf-8", "replace"))

    def reset(self):
        if not self.library.lsfg_host_reset(self.context, self.error, len(self.error)):
            self._raise()

    @staticmethod
    def pointers(frames, writable=False):
        values, strides = [], []
        for frame in frames:
            for plane in range(3):
                pointer = frame.get_write_ptr(plane) if writable else frame.get_read_ptr(plane)
                values.append(C.cast(pointer, C.c_void_p).value)
                strides.append(frame.get_stride(plane))
        return (C.c_void_p * len(values))(*values), (C.c_ssize_t * len(strides))(*strides)

    def generate(self, previous, following, output, continuing=False):
        """`continuing`: previous is the following frame of the last call."""
        pp, ps = self.pointers([previous])
        np, ns = self.pointers([following])
        op, out_stride = self.pointers(output, writable=True)
        if self._sequential:
            ok = self._sequential(self.context, pp, ps, np, ns, int(bool(continuing)), op,
                                  out_stride, self.error, len(self.error))
        else:
            ok = self.library.lsfg_host_process_planar(self.context, pp, ps, np, ns, op,
                                                       out_stride, self.error, len(self.error))
        if not ok:
            self._raise()

    def timings(self):
        """Optional bounded diagnostics (clocks require JUB_LSFG_DIAGNOSTICS=1)."""
        if not self._get_timings:
            return None
        result = _Timings()
        if not self._get_timings(self.context, C.byref(result), C.sizeof(result)):
            return None
        return {name: getattr(result, name) for name, _ in result._fields_}

    def close(self):
        context, self.context = getattr(self, "context", None), None
        if context:
            self.library.lsfg_host_destroy(context)

    def __del__(self):
        self.close()


def interpolate(clip, multiplier=2, *, dll_path=None, flow=1.0, performance=False, version="3.1"):
    """Multiply CFR video FPS with real LSFG frames; x1 is an exact bypass.

    Float16 RGB staging keeps 10-bit sources above 8-bit precision. Originals are
    retained in their source format. Generated frames are converted back to that
    same format/resolution, including its matrix/range. GPU work follows requests.
    `version` is "3.1" or "4"; LSFG 4 needs Lossless Scaling 3.3 or newer.
    """
    version = str(version)
    if version not in ("3.1", "4"):
        raise vs.Error("LSFG version must be 3.1 or 4")
    if multiplier == 1:
        return clip
    if multiplier not in (2, 3, 4):
        raise vs.Error("LSFG multiplier must be 1, 2, 3, or 4")
    if not clip.format or not clip.width or not clip.height:
        raise vs.Error("LSFG requires a constant video format and resolution")
    if clip.format.color_family not in (vs.RGB, vs.YUV):
        raise vs.Error("LSFG currently supports RGB and YUV video")
    if not clip.fps_num or not clip.fps_den:
        raise vs.Error("LSFG requires a known constant frame rate")
    dll_path = dll_path or os.environ.get("JUB_LSFG_DLL") or (
        r"C:\Program Files (x86)\Steam\steamapps\common\Lossless Scaling\Lossless.dll")
    if not Path(dll_path).is_file():
        raise vs.Error("LSFG: installed shader library not found: " + str(dll_path))

    core = vs.core
    fallback_matrix = 1 if clip.height > 576 else 6
    rgb_options = dict(format=vs.RGBH)
    if clip.format.color_family == vs.YUV:
        rgb_options["matrix_in"] = fallback_matrix
    rgb = core.resize.Bicubic(clip, **rgb_options)
    following = rgb[1:] + rgb[-1:] if clip.num_frames > 1 else rgb
    previous_repeat = core.std.Interleave([rgb] * multiplier)
    following_repeat = core.std.Interleave([following] * multiplier)
    original_repeat = core.std.Interleave([clip] * multiplier)
    # Parallel VS requests finish their upstream frames in any order, so pair N
    # can become ready before pair N-1, and VS runs this filter's callbacks one
    # at a time (waiting inside one would block the others). Running pair N
    # first would reset the optical-flow history (lower quality) and re-prime
    # three generations (slower). Instead each pair also receives the
    # `order_window` source frames before it: an early pair N first generates
    # the skipped pairs itself, strictly in order, and their own callbacks then
    # find them cached. Pairs are registered when the consumer requests them,
    # so a fresh start begins at the earliest requested pair. Larger jumps
    # (seeks) still reset.
    order_window = 4
    earlier = [rgb[0] * k + rgb[:-k] if clip.num_frames > k else rgb[0] * clip.num_frames
               for k in range(1, order_window + 1)]  # earlier[k-1][i] = rgb[max(0, i-k)]
    earlier_repeat = [core.std.Interleave([item] * multiplier) for item in earlier]
    lock = threading.Lock()
    state = {"host": None, "last": None}
    cache = OrderedDict()
    pending = set()

    def note_request(n):
        pair, phase = divmod(n, multiplier)
        if phase and pair != clip.num_frames - 1:
            with lock:
                if pair not in cache:
                    pending.add(pair)

    def generate_pair(q, previous, following):
        continuing = False
        if state["host"] is None:
            state["host"] = _Host(clip.width, clip.height, multiplier,
                                   dll_path, flow, performance, version)
        elif state["last"] is not None and q != state["last"] + 1:
            # Seeking/out-of-order requests must never reuse stale motion.
            state["host"].reset()
        else:
            continuing = state["last"] is not None
        output = [previous.copy() for _ in range(multiplier - 1)]
        try:
            state["host"].generate(previous, following, output, continuing)
        except vs.Error:
            # A failed pair leaves no trustworthy history; the next
            # request must start from a reset instead of continuing.
            state["last"] = None
            pending.discard(q)
            state["host"].reset()
            raise
        cache[q] = output
        cache.move_to_end(q)
        state["last"] = q
        pending.discard(q)
        # Keep every pair whose later phases may still be requested while
        # an early pair generates the ones before it.
        while len(cache) > order_window + 4:
            cache.popitem(last=False)

    def select(n, f):
        pair, phase = divmod(n, multiplier)
        if f[0].props.get("_Transfer") in (16, 18):
            raise vs.Error(f"LSFG {version}: this video filter currently supports SDR; HDR is not enabled")
        if phase == 0 or pair == clip.num_frames - 1:
            return f[0]

        def source(q):  # rgb[q] for pair - order_window <= q <= pair + 1
            return f[1] if q == pair + 1 else f[0] if q == pair else f[1 + pair - q]

        with lock:
            if pair not in cache:
                last, start = state["last"], pair
                pending.difference_update([q for q in pending if q < pair - order_window])
                if last is not None and pair - order_window <= last < pair - 1:
                    start = last + 1
                elif last is None or last >= pair:
                    queued = [q for q in pending if pair - order_window <= q < pair]
                    if queued and last is None:
                        start = min(queued)
                for q in range(start, pair + 1):
                    if q not in cache:
                        generate_pair(q, source(q), source(q + 1))
            # VS may request separate phases concurrently. Cached outputs are
            # immutable after generation; downstream filters receive read-only.
            return cache[pair][phase - 1]

    generated = core.std.ModifyFrame(previous_repeat,
                                     clips=[previous_repeat, following_repeat, *earlier_repeat],
                                     selector=select)
    converters = {}
    converter_lock = threading.Lock()

    def source_format(n, f):
        if n % multiplier == 0 or n // multiplier == clip.num_frames - 1:
            return original_repeat
        if clip.format.color_family == vs.RGB:
            key = (0, 0, 0)
        else:
            matrix = int(f.props.get("_Matrix", fallback_matrix))
            if matrix in (0, 2):
                matrix = fallback_matrix
            key = (matrix, int(f.props.get("_ColorRange", 1)),
                   int(f.props.get("_ChromaLocation", 0)))
        with converter_lock:
            if key not in converters:
                options = dict(format=clip.format.id, dither_type="error_diffusion")
                if clip.format.color_family == vs.YUV:
                    # Frame property _ColorRange: 0=full, 1=limited. The
                    # resizer's numeric `range` enum is the opposite. Use its
                    # named values so generated frames keep the source levels
                    # instead of switching range on every interpolation phase.
                    options.update(matrix=key[0], range_s="full" if key[1] == 0 else "limited",
                                   chromaloc=key[2])
                converters[key] = core.resize.Bicubic(generated, **options)
            return converters[key]

    output = core.std.FrameEval(original_repeat, source_format, prop_src=original_repeat,
                                clip_src=[original_repeat, generated])

    def duration(n, f):
        result = f.copy()
        result.props["_DurationNum"] = clip.fps_den
        result.props["_DurationDen"] = clip.fps_num * multiplier
        return result

    timed = core.std.ModifyFrame(output, clips=output, selector=duration)

    def requested(n):
        # Without prop_src FrameEval runs this when frame n is requested, in
        # the consumer's order and before any upstream work for it.
        note_request(n)
        return timed

    return core.std.FrameEval(timed, requested, clip_src=[timed])


def mpv_entry(namespace, multiplier):
    clip = namespace["video_in"]
    fps = namespace.get("container_fps")
    if fps and float(fps) > 0:
        fps = float(fps)
        rate = next((Fraction(n, d) for n, d in ((24000, 1001), (30000, 1001),
                                                (60000, 1001), (120000, 1001))
                     if abs(fps - n / d) < 0.002), Fraction(str(fps)).limit_denominator(1000000))
        clip = vs.core.std.AssumeFPS(clip, fpsnum=rate.numerator, fpsden=rate.denominator)
    interpolate(clip, multiplier).set_output()
