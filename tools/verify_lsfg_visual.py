"""Real GPU regressions for color flicker and temporal phase order.

Run with PlayKit Python. No player window or user media is opened.
"""
import json
import sys
from pathlib import Path

import numpy as np
import vapoursynth as vs

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "pc/native/lsfg/playkit"))
from jub_lsfg import interpolate

core = vs.core
core.num_threads = 1
results = []


def stationary(format_id, limited):
    blank = core.std.BlankClip(width=256, height=192, format=format_id,
                               length=4, fpsnum=24000, fpsden=1001)
    bits = blank.format.bits_per_sample
    low, high = ((16 << (bits - 8), 235 << (bits - 8)) if limited else (0, 2**bits - 1))
    values = [low, low + (high - low) // 4, (high + low) // 2,
              low + (high - low) * 3 // 4, high]

    def fill(n, f):
        out = f.copy()
        image = np.asarray(out[0])
        for stripe, value in enumerate(values):
            image[:, stripe * 256 // len(values):(stripe + 1) * 256 // len(values)] = value
        for plane in (1, 2):
            np.asarray(out[plane])[:] = 1 << (bits - 1)
        out.props.update({"_Matrix": 1, "_ColorRange": int(limited),
                          "_Transfer": 1, "_Primaries": 1, "_ChromaLocation": 0})
        return out

    source = core.std.ModifyFrame(blank, blank, fill)
    original = source.get_frame(0)
    original_pixels = [np.asarray(original[p]).copy().astype(np.int32) for p in range(3)]
    for multiplier in (2, 3, 4):
        output = interpolate(source, multiplier)
        max_error = 0
        for index in range(multiplier * 3):
            frame = output.get_frame(index)
            for name in ("_ColorRange", "_Matrix", "_Transfer", "_Primaries", "_ChromaLocation"):
                assert frame.props[name] == original.props[name], (format_id, limited, multiplier, index, name)
            assert frame.props["_DurationNum"] / frame.props["_DurationDen"] == 1001 / (24000 * multiplier)
            # Ignore the few transition pixels that bicubic conversion may
            # quantize. Every stationary patch must keep the same black/white
            # and gray levels in original AND all generated phases.
            for stripe in range(len(values)):
                x = (stripe * 256 // len(values) + (stripe + 1) * 256 // len(values)) // 2
                error = int(np.abs(np.asarray(frame[0])[:, x].astype(np.int32) - original_pixels[0][:, x]).max())
                max_error = max(max_error, error)
                assert error <= 1, (format_id, limited, multiplier, index, stripe, error)
            if index % multiplier == 0:
                assert all(np.array_equal(np.asarray(frame[p]), original_pixels[p]) for p in range(3))
        results.append({"test": "stationary-levels", "format": source.format.name,
                        "range": "limited" if limited else "full", "multiplier": multiplier,
                        "max_flat_patch_error_codes": max_error, "metadata_stable": True})


for format_id in (vs.YUV420P8, vs.YUV420P10):
    for limited in (True, False):
        stationary(format_id, limited)

blank = core.std.BlankClip(width=256, height=192, format=vs.RGBH,
                           length=9, fpsnum=24000, fpsden=1001)


def moving(n, f):
    out = f.copy()
    for plane in range(3):
        data = np.asarray(out[plane])
        data[:] = 0.05
        data[48:144, 40 + n * 6:104 + n * 6] = 0.85
    return out


source = core.std.ModifyFrame(blank, blank, moving)
for multiplier in (2, 3, 4):
    output = interpolate(source, multiplier)
    centers = []
    for n in range(6 * multiplier):
        frame = output.get_frame(n)
        weights = np.maximum(np.asarray(frame[0]).astype(np.float32) - 0.05, 0)
        centers.append(float((weights * np.arange(256)[None, :]).sum() / weights.sum()))
    backwards = min(b - a for a, b in zip(centers, centers[1:]))
    expected = [71.5 + n * 6 / multiplier for n in range(len(centers))]
    error = max(abs(a - b) for a, b in zip(centers, expected))
    assert backwards > -0.1, (multiplier, "backward generated phase", centers)
    assert error < 2, (multiplier, "wrong temporal phase", error, centers)
    results.append({"test": "moving-centroid", "multiplier": multiplier,
                    "max_phase_error_pixels": error, "minimum_forward_step_pixels": backwards})

folder = root / ".private/lsfg-flicker"
folder.mkdir(parents=True, exist_ok=True)
(folder / "visual-proof.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
print(json.dumps(results, indent=2))
print("LSFG stationary-level/metadata and motion-phase GPU checks passed")
