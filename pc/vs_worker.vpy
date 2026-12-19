"""mpv VapourSynth bridge. Invoked only in an isolated worker process.

mpv supplies video_in/container_fps and decodes sequentially without indexing
the complete movie. Existing profile source is copied for reproducibility;
models are read from PlayKit, and all generated engines live in bridge cache.
"""
import inspect
from fractions import Fraction
import json
import os
from pathlib import Path
import shutil

import vapoursynth as vs
from k7sfunc._external import vsmlrt

cfg = json.loads(Path(os.environ["JUB_VS_CONFIG"]).read_text(encoding="utf-8"))
engine_dir = Path(cfg["engine_dir"])
engine_dir.mkdir(parents=True, exist_ok=True)
_original_trtexec = vsmlrt.trtexec


def isolated_trtexec(*args, **kwargs):
    bound = inspect.signature(_original_trtexec).bind(*args, **kwargs)
    bound.apply_defaults()
    values = bound.arguments
    fields = inspect.signature(vsmlrt.get_engine_path).parameters
    identity = {key: values[key] for key in fields if key in values}
    identity.update(
        engine_folder=None,
        trt_version=vsmlrt.parse_trt_version(int(vs.core.trt.Version()["tensorrt_version"])),
        device_name=vs.core.trt.DeviceProperties(values["device_id"])["name"].decode().replace(" ", "-"),
    )
    original_cache = Path(vsmlrt.get_engine_path(**identity))
    isolated_cache = engine_dir / original_cache.name
    if not isolated_cache.is_file() or isolated_cache.stat().st_size < 1024:
        if original_cache.is_file() and original_cache.stat().st_size >= 1024:
            temporary = isolated_cache.with_suffix(".copying")
            shutil.copyfile(original_cache, temporary)
            temporary.replace(isolated_cache)
    kwargs["engine_folder"] = str(engine_dir)
    return _original_trtexec(*args, **kwargs)


vsmlrt.trtexec = isolated_trtexec
source_fps = Fraction(str(container_fps)).limit_denominator(1_001_000)
# mpv's dynamic source clip advertises fps=0. Interpolation libraries preserve
# that unknown value, making a doubled frame stream appear to remain 24 fps.
# The PC probe has already rejected VFR, so supply the known CFR clock before
# executing the unchanged installed recipes.
clip = vs.core.std.AssumeFPS(video_in, fpsnum=source_fps.numerator, fpsden=source_fps.denominator)
fps = float(source_fps)
for script_path in cfg.get("vs_script_paths", []) or ([cfg["vs_script_path"]] if cfg.get("vs_script_path") else []):
    script = Path(script_path)
    scope = {"video_in": clip, "container_fps": fps, "__file__": str(script), "__name__": "__vapoursynth__"}
    exec(compile(script.read_text(encoding="utf-8-sig"), str(script), "exec"), scope)
    clip = scope["clip"]
    if clip.fps_num > 0 and clip.fps_den > 0:
        fps = clip.fps_num / clip.fps_den
lsfg = cfg.get("lsfg")
if lsfg:
    # After every upscaler, before GLSL/NVENC. Motion is estimated at the decoded
    # source resolution: an upscaled frame carries no extra motion detail, while
    # flow cost grows with its area. Generation still warps the full frame.
    import sys
    sys.path.insert(0, lsfg["module_dir"])
    from jub_lsfg import interpolate
    flow = max(0.25, min(1.0, max(video_in.width / clip.width, video_in.height / clip.height)))
    clip = interpolate(clip, int(lsfg["multiplier"]), dll_path=lsfg["dll_path"], flow=flow,
                       version=lsfg.get("version", "3.1"))
    fps = clip.fps_num / clip.fps_den
if clip.width % 2 or clip.height % 2:
    raise ValueError("This raw transport requires even output dimensions")
metadata = Path(cfg["metadata_path"])
temporary_metadata = metadata.with_suffix(".pending")
temporary_metadata.write_text(json.dumps({"width": clip.width, "height": clip.height, "fps": fps}), encoding="utf-8")
# Windows can briefly lock a just-written file (antivirus scan); retry.
import time
for attempt in range(40):
    try:
        temporary_metadata.replace(metadata)
        break
    except PermissionError:
        if attempt == 39:
            raise
        time.sleep(0.05)
clip.set_output()
