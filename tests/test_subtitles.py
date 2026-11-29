"""Subtitle bundles retain complete original cues independently of video seek."""
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import threading
import unittest

from pc.config import BridgeConfig
from pc.subtitles import prepare_subtitle_bundle
from pc.worker import Worker


class SubtitleBundleTests(unittest.TestCase):
    def test_no_subtitles_does_not_start_a_processor(self):
        result = prepare_subtitle_bundle({}, "unused", "unused.mkv", source_streams=[{"codec_type": "video"}])
        self.assertIsNone(result)

    def test_cancelled_generation_does_not_start_a_processor(self):
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(InterruptedError):
            prepare_subtitle_bundle({}, "unused", "unused.mkv", stop_event=cancelled)

    def test_original_cues_external_track_and_font_bytes_are_preserved(self):
        config = BridgeConfig()
        if not Path(config.ffmpeg_path).is_file():
            self.skipTest("Local Jellyfin FFmpeg is unavailable")
        base = Path(__file__).resolve().parents[1] / ".private" / "subtitle-unit-tests"
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as temporary:
            root = Path(temporary)
            ass = root / "source.ass"
            ass.write_text(r"""[Script Info]
ScriptType: v4.00+
PlayResX: 320
PlayResY: 180
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,24,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,5,10,10,10,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:03.00,Default,,0,0,0,,earlier cue
Dialogue: 0,0:00:05.00,0:00:12.00,Default,,0,0,0,,{\move(40,90,260,90,0,7000)}active cue at resume7
""", encoding="utf-8")
            sidecar = root / "external.srt"
            sidecar.write_text("1\n00:00:08,000 --> 00:00:10,000\nexternal cue\n", encoding="utf-8")
            source = root / "source.mkv"
            command = [config.ffmpeg_path, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "color=size=16x16:rate=24", "-i", str(ass), "-map", "0:v", "-map", "1:s", "-c:v", "libx264", "-preset", "ultrafast", "-c:s", "ass", "-metadata:s:s", "language=eng", "-t", "14"]
            font = Path(r"C:\Windows\Fonts\arial.ttf")
            if font.is_file():
                command += ["-attach", str(font), "-metadata:s:t", "mimetype=application/x-truetype-font", "-metadata:s:t", "filename=BridgeFixture.ttf"]
            subprocess.run([*command, str(source)], check=True, capture_output=True, timeout=30)

            def probe(path):
                data = subprocess.check_output([config.ffprobe_path, "-v", "error", "-show_streams", "-show_packets", "-show_data_hash", "sha256", "-of", "json", str(path)], timeout=15)
                return json.loads(data)

            original = probe(source)
            worker = Worker(config, "reference", str(source), root / "unused-video.mkv")
            try:
                bundle = prepare_subtitle_bundle(config, str(source), root / "subtitles.mkv", source_streams=original["streams"], subtitle_urls=[str(sidecar)], stop_event=worker._stop, spawn=worker._spawn)
            finally:
                worker.stop()
            actual = probe(bundle["path"])
            self.assertEqual(bundle["timeBase"], "source")
            self.assertEqual(len(bundle["tracks"]), 2)
            self.assertEqual([row["codec_type"] for row in actual["streams"]].count("video"), 0)
            subtitles = [row for row in actual["packets"] if row["stream_index"] == 0]
            prior = [row for row in original["packets"] if row["stream_index"] == 1]
            identity = lambda rows: [(row["data_hash"], row["pts_time"], row["duration_time"]) for row in rows]
            self.assertEqual(identity(subtitles), identity(prior))
            self.assertEqual([(float(row["pts_time"]), float(row["duration_time"])) for row in subtitles], [(0, 3), (5, 7)])
            external = [row for row in actual["packets"] if row["stream_index"] == 1]
            self.assertEqual([(float(row["pts_time"]), float(row["duration_time"])) for row in external], [(8, 2)])
            attachments = lambda rows: [row["extradata_hash"] for row in rows if row["codec_type"] == "attachment"]
            self.assertEqual(attachments(actual["streams"]), attachments(original["streams"]))
            self.assertFalse((root / "subtitles.partial.mkv").exists())
            # Shift only the original container by10s. Its subtitles must stay
            # on the same playback clock; independent sidecars must keep their
            # own cue times, including a PGS stream whose first packet is at5s.
            shifted = root / "shifted.mkv"
            subprocess.run([config.ffmpeg_path, "-v", "error", "-nostdin", "-y", "-i", str(source), "-map", "0", "-c", "copy", "-output_ts_offset", "10", str(shifted)], check=True, capture_output=True, timeout=30)
            pgs = root / "external.sup"
            segments = []
            for number, seconds in enumerate((5, 12)):
                payload = struct.pack(">HHBHBBBB", 320, 180, 0x10, number, 0, 0, 0, 0)
                segments.append(struct.pack(">2sIIBH", b"PG", seconds * 90000, seconds * 90000, 0x16, len(payload)) + payload)
                segments.append(struct.pack(">2sIIBH", b"PG", seconds * 90000, seconds * 90000, 0x80, 0))
            pgs.write_bytes(b"".join(segments))
            shifted_bundle = prepare_subtitle_bundle(config, str(shifted), root / "normalized.mkv", source_streams=original["streams"], source_start_seconds=10, subtitle_urls=[str(sidecar), str(pgs)])
            normalized = probe(shifted_bundle["path"])
            self.assertEqual(identity([row for row in normalized["packets"] if row["stream_index"] == 0]), identity(prior))
            self.assertEqual([float(row["pts_time"]) for row in normalized["packets"] if row["stream_index"] == 1], [8])
            self.assertEqual([float(row["pts_time"]) for row in normalized["packets"] if row["stream_index"] == 2], [5, 12])


if __name__ == "__main__":
    unittest.main()
