import io
import json
from contextlib import ExitStack
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pc"))
from worker import Worker
from worker import probe_source
from worker import video_encoder_options


class MediaWorkerTests(unittest.TestCase):
    def worker(self):
        return Worker({"mpv_root": str(Path(__file__).parent)}, "reference", "http://127.0.0.1/source/opaque/media", Path(__file__).parent / "unused.mkv")

    def test_short_subtitle_tail_cannot_move_video_progress_backwards(self):
        worker = self.worker()
        worker._update(outputFps=24)
        progress = io.BytesIO(b"frame=600\nout_time_us=25000000\nspeed=1.1x\nframe=720\nout_time_us=12000000\nspeed=0.442x\nprogress=end\n")
        worker._reader(progress, progress=True)
        self.assertEqual(worker.status["encodedFrames"], 720)
        self.assertEqual(worker.status["encodedSeconds"], 30)

    def test_stopped_generation_cannot_launch_any_new_process(self):
        worker = self.worker()
        worker.stop()
        with patch("worker.subprocess.Popen") as spawn:
            with self.assertRaisesRegex(RuntimeError, "stopped"):
                worker._spawn(["must-not-launch"])
            spawn.assert_not_called()

    def test_output_path_cannot_change_with_decoder_working_directory(self):
        worker = Worker({"mpv_root": str(Path(__file__).parent)}, "reference", "http://127.0.0.1/source/opaque/media", "relative-proof/media.mkv")
        self.assertEqual(worker.output_path, Path("relative-proof/media.mkv").resolve())

    def test_unproven_gpu_packing_cannot_be_enabled_as_lossless(self):
        with self.assertRaisesRegex(ValueError, "native-resolution lossless verification failed"):
            Worker({"mpv_root": str(Path(__file__).parent), "atlas_gpu_pack": True}, "reference-rgb", "http://127.0.0.1/source/opaque/media", "unused.mkv")

    def test_high_quality_hevc_uses_bounded_vbr_main10_without_lossless_mode(self):
        arguments = video_encoder_options({}, {"rgb": False, "quality": "high"})
        options = dict(zip(arguments[::2], arguments[1::2]))
        self.assertEqual({key: options[key] for key in ("-c:v", "-preset", "-tune", "-rc", "-cq", "-b:v", "-maxrate", "-bufsize", "-profile:v", "-pix_fmt", "-g", "-bf", "-color_range")},
                         {"-c:v": "hevc_nvenc", "-preset": "p3", "-tune": "hq", "-rc": "vbr", "-cq": "16", "-b:v": "0", "-maxrate": "100M", "-bufsize": "200M", "-profile:v": "main10", "-pix_fmt": "p010le", "-g": "48", "-bf": "0", "-color_range": "tv"})
        self.assertNotIn("-qp", options)
        with self.assertRaisesRegex(ValueError, "direct YUV420"):
            video_encoder_options({}, {"rgb": True, "quality": "high", "rgbTransport": "planes"})

    def test_high_quality_config_bounds_reject_ambiguous_or_invalid_values(self):
        profile = {"rgb": False, "quality": "high"}
        for name, values in (("stream_cq", (-1, 52, True, "16", 16.0)),
                             ("stream_maxrate_mbps", (9, 301, False, "100", 100.0))):
            for value in values:
                with self.subTest(name=name, value=value), self.assertRaisesRegex(ValueError, name):
                    video_encoder_options({name: value}, profile)
        for cq, rate in ((0, 10), (51, 300)):
            options = video_encoder_options({"stream_cq": cq, "stream_maxrate_mbps": rate}, profile)
            self.assertEqual(options[options.index("-cq") + 1], str(cq))
            self.assertEqual(options[options.index("-maxrate") + 1], f"{rate}M")
            self.assertEqual(options[options.index("-bufsize") + 1], f"{rate * 2}M")

    def test_strict_encoder_option_lists_are_unchanged(self):
        common = ["-tune", "lossless", "-rc", "constqp", "-qp", "0", "-profile:v", "main10", "-pix_fmt", "p010le", "-g", "24", "-bf", "0"]
        for rgb, transport, preset, color_range in ((False, "planes", "p4", "tv"), (True, "planes", "p1", "pc"), (True, "atlas", "p1", "pc")):
            with self.subTest(rgb=rgb, transport=transport):
                expected = ["-c:v", "hevc_nvenc", "-preset", preset, *common, "-color_range", color_range, "-colorspace", "bt709"]
                self.assertEqual(video_encoder_options({}, {"rgb": rgb, "rgbTransport": transport}), expected)
        self.assertEqual(video_encoder_options({}, {"rgb": True, "rgbTransport": "ffv1"}),
                         ["-c:v", "ffv1", "-level", "3", "-coder", "1", "-context", "1", "-g", "1", "-slices", "16", "-slicecrc", "1", "-pix_fmt", "gbrp10le", "-color_range", "pc", "-colorspace", "0"])

    def test_high_quality_command_keeps_gpu_yuv_path_without_rgb_packing(self):
        base = Path(__file__).resolve().parents[1] / ".private" / "encoder-unit-tests"
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as temporary, ExitStack() as patches:
            directory = Path(temporary)
            profile = {"id": "fixture-hq", "rgb": False, "quality": "high", "videoFormat": "hevc-main10-high-quality-yuv420"}
            patches.enter_context(patch("worker.resolve_profile", return_value=profile))
            worker = Worker({"mpv_root": str(directory), "work_dir": str(directory), "ffmpeg_path": "fixture-encoder"}, profile, "http://127.0.0.1/source/opaque/media", directory / "stream.mkv")
            probe = {"width": 1920, "height": 1080, "sar": "1", "fps": "24", "fpsFloat": 24,
                     "durationSeconds": 10, "sourceStartSeconds": 0, "streams": [{"codec_type": "video"}]}
            patches.enter_context(patch("worker.probe_source", return_value=probe))
            patches.enter_context(patch("worker.prepare_profile", return_value={"vs_script_path": None, "vs_script_paths": [], "shader_path": None}))
            patches.enter_context(patch.object(worker, "_flow_loop"))
            patches.enter_context(patch.object(worker, "_reader"))
            for name in ("planes_filter_graph", "atlas_filter_graph", "atlas_gpu_filter", "atlas_attach_chroma"):
                patches.enter_context(patch("worker." + name, side_effect=AssertionError("HQ must not pack RGB planes")))
            commands = []

            def spawn(command, **kwargs):
                commands.append(command)
                if command[0].endswith("mpv.exe"):
                    metadata = Path(json.loads(Path(kwargs["env"]["JUB_VS_CONFIG"]).read_text())["metadata_path"])
                    metadata.write_text(json.dumps({"width": 3840, "height": 2160, "fps": 24}))
                else:
                    worker.output_path.write_bytes(b"processed video" * 1024)
                return SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(), stderr=io.BytesIO(), returncode=0, poll=lambda: 0, wait=lambda timeout: 0)

            patches.enter_context(patch.object(worker, "_spawn", side_effect=spawn))
            worker._execute()
            command = commands[-1]
            self.assertEqual(command[0], "fixture-encoder")
            self.assertIn("libplacebo=", command[command.index("-vf") + 1])
            self.assertIn("libplacebo=w=3840:h=2160:", command[command.index("-vf") + 1])
            self.assertEqual((worker.status["width"], worker.status["height"]), (3840, 2160))
            self.assertIn("--hr-seek=yes", commands[0])
            self.assertIn("--hr-seek-framedrop=no", commands[0])
            self.assertIn("format=yuv420p10le", command[command.index("-vf") + 1])
            self.assertNotIn("hwdownload", command[command.index("-vf") + 1])
            self.assertNotIn("-filter_complex", command)
            self.assertEqual(command[command.index("-pix_fmt") + 1], "p010le")
            self.assertEqual(command[command.index("-max_interleave_delta") + 1], "250000")
            self.assertEqual(worker.status["state"], "complete")

    def test_high_quality_lsfg_generates_after_shaders_in_its_own_stage(self):
        base = Path(__file__).resolve().parents[1] / ".private" / "encoder-unit-tests"
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as temporary, ExitStack() as patches:
            directory = Path(temporary)
            profile = {"id": "fixture-lsfg-hq", "rgb": False, "quality": "high", "videoFormat": "hevc-main10-high-quality-yuv420"}
            patches.enter_context(patch("worker.resolve_profile", return_value=profile))
            worker = Worker({"mpv_root": str(directory), "work_dir": str(directory), "ffmpeg_path": "fixture-encoder"}, profile, "http://127.0.0.1/source/opaque/media", directory / "stream.mkv")
            probe = {"width": 1920, "height": 1080, "sar": "1", "fps": "24000/1001", "fpsFloat": 24000 / 1001,
                     "durationSeconds": 10, "sourceStartSeconds": 0, "streams": [{"codec_type": "video"}]}
            patches.enter_context(patch("worker.probe_source", return_value=probe))
            manifest = {"vs_script_path": None, "vs_script_paths": [], "shader_path": str(directory / "processing.glsl"),
                        "lsfg": {"multiplier": 2, "module_dir": "fixture-module", "dll_path": "fixture-Lossless.dll"}}
            patches.enter_context(patch("worker.prepare_profile", return_value=manifest))
            patches.enter_context(patch("worker.lsfg_pipe_executable", return_value=Path("fixture-lsfg.exe")))
            patches.enter_context(patch.object(worker, "_reader"))
            commands, spawned, processes, vs_configs = [], [], [], []

            def spawn(command, **kwargs):
                commands.append(command)
                spawned.append(kwargs)
                process = make_process(command, kwargs)
                processes.append(process)
                return process

            def make_process(command, kwargs):
                code = 0
                if command[0].endswith("mpv.exe"):
                    config = json.loads(Path(kwargs["env"]["JUB_VS_CONFIG"]).read_text())
                    vs_configs.append(config)
                    Path(config["metadata_path"]).write_text(json.dumps({"width": 3840, "height": 2160, "fps": 24000 / 1001}))
                elif command[0] == "fixture-lsfg.exe":
                    code = 5  # the encoder stopped reading first: not a failure
                elif "-c:v" in command and command[command.index("-c:v") + 1] == "rawvideo":
                    code = 1  # render stage then saw the closed pipe
                else:
                    worker.output_path.write_bytes(b"processed video" * 1024)
                return SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(), stderr=io.BytesIO(), returncode=0,
                                       poll=lambda: 0, wait=lambda timeout, code=code: code)

            patches.enter_context(patch.object(worker, "_spawn", side_effect=spawn))
            worker._execute()
            self.assertEqual(len(commands), 4)  # mpv, render, LSFG, encoder
            self.assertIsNone(vs_configs[0]["lsfg"])  # never inside VapourSynth here
            render, lsfg, encoder = commands[1:]
            self.assertIn("custom_shader_path=", render[render.index("-vf") + 1])
            self.assertEqual(render[render.index("-framerate") + 1], "24000/1001")
            self.assertEqual(render[-3:], ["-f", "rawvideo", "-nostats", "pipe:1"][-3:])
            options = dict(zip(lsfg[1::2], lsfg[2::2]))
            self.assertEqual(options, {"--width": "3840", "--height": "2160", "--multiplier": "2",
                                       "--flow": "0.500000", "--dll": "fixture-Lossless.dll"})
            self.assertIs(spawned[2]["stdin"], processes[1].stdout)  # render -> LSFG
            self.assertIs(spawned[3]["stdin"], processes[2].stdout)  # LSFG -> encoder
            self.assertEqual(encoder[encoder.index("-framerate") + 1], "48000/1001")
            self.assertEqual(encoder[encoder.index("-video_size") + 1], "3840x2160")
            self.assertEqual(encoder[encoder.index("-pixel_format") + 1], "yuv420p10le")
            self.assertEqual(encoder[encoder.index("-vf") + 1], "setsar=1/1")
            self.assertNotIn("libplacebo", " ".join(encoder))
            self.assertEqual(encoder[encoder.index("-pix_fmt") + 1], "p010le")
            self.assertAlmostEqual(worker.status["outputFps"], 48000 / 1001)
            self.assertEqual(worker.status["lsfgStage"], "after-shaders")
            self.assertEqual(worker.status["state"], "complete")

    def probe(self, data):
        result = type("Result", (), {"returncode": 0, "stdout": json.dumps(data), "stderr": ""})()
        with patch("worker.subprocess.run", return_value=result):
            return probe_source({"ffprobe_path": "unused"}, "http://127.0.0.1/source/opaque/media")

    def test_matroska_end_tags_normalize_nonzero_source_origin(self):
        for origin in (0, 10):
            data = {"format": {"format_name": "matroska,webm", "start_time": str(origin), "duration": str(14.266 + origin)}, "streams": [
                {"codec_type": "video", "width": 1920, "height": 1080, "avg_frame_rate": "24/1", "r_frame_rate": "24/1", "tags": {"DURATION": f"00:00:{14+origin}.250"}},
                {"codec_type": "audio", "tags": {"DURATION": f"00:00:{14+origin}.266"}},
            ]}
            result = self.probe(data)
            self.assertAlmostEqual(result["durationSeconds"], 14.266)
            self.assertEqual(result["sourceStartSeconds"], origin)

    def test_elapsed_duration_keeps_later_audio_end_offset(self):
        data = {"format": {"format_name": "matroska,webm", "start_time": "10"}, "streams": [
            {"codec_type": "video", "width": 1920, "height": 1080, "avg_frame_rate": "24/1", "duration": "14", "start_time": "10"},
            {"codec_type": "audio", "duration": "14", "start_time": "10.25"},
        ]}
        self.assertEqual(self.probe(data)["durationSeconds"], 14.25)

    def test_render_budget_advances_per_frame_without_hysteresis(self):
        worker = self.worker()
        with patch("worker.time.monotonic", return_value=100):
            worker.set_flow_control(10, False)
        self.assertEqual(worker._frame_budget(26 * 24 - 1, 24, 100)[0], 0)
        self.assertAlmostEqual(worker._frame_budget(26 * 24, 24, 100)[0], 1 / 24)
        self.assertEqual(worker._frame_budget(26 * 24, 24, 100 + 1 / 24)[0], 0)

    def test_paused_player_fills_small_buffer_then_idles(self):
        worker = self.worker()
        with patch("worker.time.monotonic", return_value=100):
            worker.set_flow_control(10, True)
        self.assertEqual(worker._frame_budget(12 * 24 - 1, 24, 200)[0], 0)
        self.assertGreater(worker._frame_budget(12 * 24, 24, 200)[0], 0)
        with patch("worker.time.monotonic", return_value=200):
            worker.set_flow_control(10, False)
        self.assertEqual(worker._frame_budget(12 * 24, 24, 200)[0], 0)


if __name__ == "__main__":
    unittest.main()
