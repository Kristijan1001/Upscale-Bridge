"""Create a short, non-private MKV for end-to-end bridge diagnostics."""
import argparse
import subprocess
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffmpeg", default=r"C:\Library\General\Utilities\Programs\Shoko\Jellyfin\Jellyfin Server\ffmpeg.exe")
    parser.add_argument("--seconds", type=int, default=30)
    parser.add_argument("--size", choices=("1280x720", "1920x1080"), default="1280x720")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / ".private" / "test-media" / "bridge-test.mkv")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    subtitle = args.output.with_suffix(".ass")
    subtitle.write_text("""[Script Info]
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720
WrapStyle: 0
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,40,&H00FFFFFF,&H000000FF,&H00202020,&H80000000,-1,0,0,0,100,100,0,0,1,2,1,2,30,30,40,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,Upscale Bridge - video + audio + ASS test
Dialogue: 0,0:00:05.00,0:00:12.00,Default,,0,0,0,,Subtitle switching and seek synchronization
Dialogue: 0,0:00:12.00,0:01:00.00,Default,,0,0,0,,General profile: PC processing, tablet playback
""", encoding="utf-8")
    command = [args.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-f", "lavfi", "-i", f"testsrc2=size={args.size}:rate=24", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-i", str(subtitle), "-t", str(args.seconds), "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "flac", "-c:s", "ass", "-metadata", "title=Upscale Bridge Test", "-metadata:s:a:0", "language=eng", "-metadata:s:s:0", "language=eng", str(args.output)]
    subprocess.run(command, check=True, timeout=90)
    print(f"Created {args.seconds}s MKV with video, FLAC audio and ASS subtitles: {args.output}")


if __name__ == "__main__":
    main()
