"""Verify native-size rendered RGB through the exact HEVC atlas transport."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rgb_atlas import filter_graph, unpack_gbrp10le


def run(command):
    result = subprocess.run(command, capture_output=True, timeout=90)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffmpeg", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--width", type=int, default=2960)
    parser.add_argument("--height", type=int, default=1664)
    parser.add_argument("--frames", type=int, default=2)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    rgb = args.output / "reference.gbrp10le"
    encoded = args.output / "native-atlas.mkv"
    decoded = args.output / "decoded.yuv420p10le"
    prefix = [str(args.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    run(prefix + ["-i", str(args.reference), "-map", "0:v:0", "-frames:v", str(args.frames), "-pix_fmt", "gbrp10le", "-f", "rawvideo", str(rgb)])
    start = time.monotonic()
    run(prefix + ["-f", "rawvideo", "-pixel_format", "gbrp10le", "-video_size", f"{args.width}x{args.height}", "-framerate", "24", "-color_range", "pc", "-i", str(rgb), "-filter_complex", filter_graph("0:v", "atlas"), "-map", "[atlas]", "-an", "-c:v", "hevc_nvenc", "-preset", "p4", "-tune", "lossless", "-rc", "constqp", "-qp", "0", "-profile:v", "main10", "-pix_fmt", "p010le", "-g", "24", "-bf", "0", "-color_range", "pc", "-colorspace", "bt709", "-color_trc", "bt709", "-color_primaries", "bt709", str(encoded)])
    encode_seconds = time.monotonic() - start
    run(prefix + ["-i", str(encoded), "-pix_fmt", "yuv420p10le", "-f", "rawvideo", str(decoded)])
    reference = rgb.read_bytes()
    frame_bytes = args.width * args.height * 12
    atlas_bytes = decoded.read_bytes()
    reconstructed = b"".join(unpack_gbrp10le(atlas_bytes[index * frame_bytes:(index + 1) * frame_bytes], args.width, args.height) for index in range(args.frames))
    expected = args.width * args.height * 6 * args.frames
    report = {"scope": "Native post-shader RGB10 samples through exact atlas graph, NVENC HEVC Main10 and inverse LUMA-tile extraction on PC", "logicalWidth": args.width, "logicalHeight": args.height, "encodedWidth": args.width * 2, "encodedHeight": args.height * 2, "frames": args.frames, "referenceBytes": len(reference), "expectedReferenceBytes": expected, "encodedBytes": encoded.stat().st_size, "encodeWallSeconds": round(encode_seconds, 3), "referenceSha256": hashlib.sha256(reference).hexdigest(), "reconstructedSha256": hashlib.sha256(reconstructed).hexdigest(), "rgbSamplesExact": reference == reconstructed and len(reference) == expected}
    (args.output / "proof.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    if not report["rgbSamplesExact"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
