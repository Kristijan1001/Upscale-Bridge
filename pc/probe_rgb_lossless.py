"""Verify FFV1 preserves every sample of one actual post-shader RGB render.

The filter graph renders once, then splits the exact same RGB samples into an
uncompressed reference and FFV1. This tests transport quantization, not display
ICC equivalence or Android decoder throughput.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            value.update(chunk)
    return value.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffmpeg", type=Path, required=True)
    parser.add_argument("--shader", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    reference = args.output / "postshader-reference.gbr10"
    encoded = args.output / "postshader-ffv1.mkv"
    decoded = args.output / "postshader-decoded.gbr10"
    shader = str(args.shader.resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    prefix = [str(args.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    render = "format=yuv420p10le,setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=limited,libplacebo=w=640:h=360:format=gbrp10le:colorspace=gbr:range=full:color_primaries=bt709:color_trc=bt709:dithering=none:custom_shader_path='" + shader + "',split=2[raw][enc]"
    command = prefix + ["-init_hw_device", "vulkan=bridge:0", "-filter_hw_device", "bridge", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24:duration=1", "-filter_complex", render, "-map", "[raw]", "-c:v", "rawvideo", "-pix_fmt", "gbrp10le", "-f", "rawvideo", str(reference), "-map", "[enc]", "-c:v", "ffv1", "-level", "3", "-coder", "1", "-context", "1", "-g", "1", "-slices", "16", "-slicecrc", "1", "-pix_fmt", "gbrp10le", "-colorspace", "0", "-color_range", "pc", str(encoded)]
    subprocess.run(command, check=True, timeout=60, capture_output=True)
    subprocess.run(prefix + ["-i", str(encoded), "-map", "0:v:0", "-pix_fmt", "gbrp10le", "-f", "rawvideo", str(decoded)], check=True, timeout=45, capture_output=True)
    expected_bytes = 640 * 360 * 6 * 24
    report = {"referenceDefinition": "One libplacebo Anime4K shader render, clipped to display RGB bounds and quantized once to full-range planar 10-bit RGB", "width": 640, "height": 360, "frames": 24, "pixelFormat": "gbrp10le", "shaderSha256": digest(args.shader), "referenceSha256": digest(reference), "decodedSha256": digest(decoded), "expectedBytes": expected_bytes, "referenceBytes": reference.stat().st_size, "decodedBytes": decoded.stat().st_size, "encodedBytes": encoded.stat().st_size}
    report["exactSampleMatch"] = report["referenceSha256"] == report["decodedSha256"] and report["referenceBytes"] == report["decodedBytes"] == expected_bytes
    (args.output / "proof.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    if not report["exactSampleMatch"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
