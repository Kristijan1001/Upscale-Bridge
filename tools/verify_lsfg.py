"""Bounded real GPU proof for the LSFG host and production VapourSynth adapter.

Run with PlayKit's own Python (VapourSynth and NumPy are required).
This creates no player windows or network streams.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np
import vapoursynth as vs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pc/native/lsfg/playkit"))
from jub_lsfg import interpolate

core = vs.core
core.num_threads = 1
base = core.std.BlankClip(width=256, height=192, format=vs.RGBH,
                          length=6, fpsnum=24000, fpsden=1001)


def moving_picture(n, f):
    frame = f.copy()
    yy, xx = np.indices((192, 256))
    for plane in range(3):
        image = np.asarray(frame[plane])
        image[:] = (0.08 + ((xx - 5 * n) % 96) / 480 + (yy % 48) / 900 + plane / 40)
        image[48:128, 40 + n * 5:100 + n * 5] = (0.85, 0.4, 0.2)[plane]
    return frame


source = core.std.ModifyFrame(base, base, moving_picture)
assert interpolate(source, 1) is source
evidence = []
for multiplier in (2, 3, 4):
    started = time.monotonic()
    output = interpolate(source, multiplier)
    assert output.num_frames == 6 * multiplier
    assert output.fps_num * source.fps_den == source.fps_num * multiplier * output.fps_den
    arrays = []
    for index in range(output.num_frames):
        frame = output.get_frame(index)
        picture = np.stack([np.asarray(frame[p]).copy() for p in range(3)])
        assert np.isfinite(picture).all(), (multiplier, index, "nonfinite pixels")
        assert frame.props["_DurationNum"] / frame.props["_DurationDen"] == 1001 / (24000 * multiplier)
        if index % multiplier == 0:
            original = source.get_frame(index // multiplier)
            assert all(np.array_equal(picture[p], np.asarray(original[p])) for p in range(3)), "original frame changed"
        arrays.append(picture)
    # A real generated phase must differ from both real endpoints.
    a, generated, b = arrays[multiplier], arrays[multiplier + 1], arrays[multiplier * 2]
    differences = [float(np.abs(generated.astype(np.float32) - real).mean()) for real in (a, b)]
    assert min(differences) > 0.00001, (multiplier, "duplicated input instead of generating", differences)
    # Force out-of-order frame requests using cache-disabled nodes in a second
    # short sequence; a discontinuity must reset temporal state, not hang.
    output.std.SetVideoCache(mode=0)
    for index in (multiplier + 1, multiplier * 4 + 1, 1):
        output.get_frame(index)
    evidence.append({"multiplier": multiplier, "fps": str(output.fps),
                     "frames": output.num_frames, "source_frames_bit_exact": True,
                     "generated_difference_from_endpoints": differences,
                     "elapsed_seconds": round(time.monotonic() - started, 3)})
    print(json.dumps(evidence[-1]), flush=True)
folder = ROOT / ".private/lsfg-proof"
folder.mkdir(parents=True, exist_ok=True)
(folder / "proof.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
print("LSFG x1/x2/x3/x4 GPU/VS proof passed", flush=True)
