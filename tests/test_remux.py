"""Actual FFmpeg regression: copied tracks must stay aligned after input seek."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from pc.config import BridgeConfig
from pc.remux import timestamp_options


class RemuxSeekTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = BridgeConfig()
        if not Path(cls.config.ffmpeg_path).is_file():
            raise unittest.SkipTest("Local Jellyfin FFmpeg is unavailable")
        root = Path(__file__).resolve().parents[1] / ".private" / "remux-unit-tests"
        root.mkdir(parents=True, exist_ok=True)
        cls.temporary = tempfile.TemporaryDirectory(dir=root)
        cls.root = Path(cls.temporary.name)
        subtitle = cls.root / "source.ass"
        subtitle.write_text("""[Script Info]
ScriptType: v4.00+
PlayResX: 640
PlayResY: 360
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,2,10,10,10,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,expired before seek
Dialogue: 0,0:00:05.00,0:00:12.00,Default,,0,0,0,,active during seek
Dialogue: 0,0:00:12.00,0:00:16.00,Default,,0,0,0,,upcoming after seek
""", encoding="utf-8")
        cls.source = cls.root / "source.mkv"
        cls.run_ffmpeg(["-f", "lavfi", "-i", "color=size=16x16:rate=24", "-f", "lavfi", "-i",
                        "sine=frequency=440:sample_rate=48000", "-i", str(subtitle), "-t", "14",
                        "-map", "0:v", "-map", "1:a", "-map", "2:s", "-c:v", "libx264",
                        "-preset", "ultrafast", "-c:a", "flac", "-c:s", "ass", str(cls.source)])

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    @classmethod
    def run_ffmpeg(cls, args):
        result = subprocess.run([cls.config.ffmpeg_path, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args],
                                capture_output=True, timeout=30)
        if result.returncode:
            raise AssertionError(result.stderr.decode(errors="replace"))

    def packets(self, path):
        data = subprocess.check_output([self.config.ffprobe_path, "-v", "error", "-show_packets", "-show_data_hash", "sha256",
                                        "-show_entries", "packet=stream_index,pts_time,duration_time,data_hash", "-of", "json", str(path)], timeout=10)
        return json.loads(data)["packets"]

    def test_resume_preserves_audio_packet_timeline_and_active_ass(self):
        output = self.root / "resumed.mkv"
        self.run_ffmpeg(["-f", "lavfi", "-i", "color=size=16x16:rate=24", "-ss", "7", "-i", str(self.source),
                         "-map", "0:v", "-map", "1:a", "-map", "1:s", "-c:v", "libx264", "-preset", "ultrafast",
                         "-c:a", "copy", "-c:s", "copy", *timestamp_options(7), "-t", "6", str(output)])
        source, result = self.packets(self.source), self.packets(output)
        video = [row for row in result if row["stream_index"] == 0]
        self.assertEqual(float(video[0]["pts_time"]), 0)
        self.assertEqual(len(video), 144)
        originals = {row["data_hash"]: row for row in source if row["stream_index"] == 1}
        audio = [row for row in result if row["stream_index"] == 1]
        self.assertLess(float(audio[0]["pts_time"]), 0.096)
        for row in audio:
            original = originals[row["data_hash"]]
            self.assertAlmostEqual(float(row["pts_time"]), float(original["pts_time"]) - 7, places=6)
        subtitles = [row for row in result if row["stream_index"] == 2]
        self.assertEqual([(float(row["pts_time"]), float(row["duration_time"])) for row in subtitles], [(0, 5), (5, 7), (12, 4)])
