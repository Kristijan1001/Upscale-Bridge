"""A full-file subtitle remux cannot hold up the sequential video pipeline."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pc"))
from worker import Worker


class FakeProcess:
    def __init__(self, finished):
        self.finished = finished
        self.stdout = io.BytesIO()
        self.stderr = io.BytesIO()
        self.returncode = None
        self.terminated = False

    def poll(self):
        if self.returncode is None and self.finished.is_set():
            self.returncode = 0
        return self.returncode

    def wait(self, timeout=None):
        if self.poll() is None and not self.finished.wait(timeout):
            raise subprocess.TimeoutExpired("fixture", timeout)
        return self.poll()

    def terminate(self):
        self.terminated = True
        self.returncode = -15
        self.finished.set()

    kill = terminate


@unittest.skip("Retired path: subtitles are now muxed inline by the packet-mux stage "
               "(subtitleMode 'inline'); Worker no longer starts _prepare_subtitles")
class ConcurrentSubtitleStartupTests(unittest.TestCase):
    def setUp(self):
        base = Path(__file__).resolve().parents[1] / ".private" / "startup-unit-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=base)
        self.root = Path(self.temporary.name)
        self.subtitle_started = threading.Event()
        self.subtitle_release = threading.Event()
        self.subtitle_cleanup = threading.Event()
        self.subtitle_failed = threading.Event()
        self.video_finished = threading.Event()
        self.video_running = threading.Event()
        self.video_eof = threading.Event()
        self.bundle_failure = None
        self.processes = {}
        self.probe = {"width": 320, "height": 180, "sar": "1", "fps": "24", "fpsFloat": 24,
                      "durationSeconds": 120, "sourceStartSeconds": 10,
                      "streams": [{"index": 0, "codec_type": "video"}, {"index": 1, "codec_type": "subtitle", "codec_name": "ass"}]}
        config = {"mpv_root": str(self.root), "work_dir": str(self.root), "ffmpeg_path": "fixture-encoder"}

        def updated(status):
            if status["state"] == "running":
                self.video_running.set()
            if status.get("videoComplete"):
                self.video_eof.set()
            if status.get("subtitleState") == "error":
                self.subtitle_failed.set()

        self.worker = Worker(config, "reference", "http://127.0.0.1/source/opaque/0", self.root / "stream.mkv", start_seconds=7, on_update=updated)
        manifest = {"vs_script_path": None, "vs_script_paths": [], "shader_path": None}
        self.patches = [patch("worker.probe_source", return_value=self.probe),
                        patch("worker.prepare_profile", return_value=manifest),
                        patch("worker.prepare_subtitle_bundle", side_effect=self.prepare_bundle),
                        patch("worker.subprocess.Popen", side_effect=self.popen),
                        patch.object(self.worker, "_flow_loop")]
        for mock in self.patches:
            mock.start()

    def tearDown(self):
        self.subtitle_release.set()
        self.worker.stop()
        for process in self.processes.values():
            process.stdout.close()
            process.stderr.close()
        for mock in reversed(self.patches):
            mock.stop()
        self.temporary.cleanup()

    def popen(self, command, **kwargs):
        if command[0] == "fixture-subtitle-remux":
            process = FakeProcess(threading.Event())
            self.processes["subtitles"] = process
            return process
        if command[0].endswith("mpv.exe"):
            metadata_path = Path(json.loads(Path(kwargs["env"]["JUB_VS_CONFIG"]).read_text())["metadata_path"])
            metadata_path.write_text(json.dumps({"width": 320, "height": 180, "fps": 24}))
            kind = "decoder"
        elif len(command) > 1 and str(command[1]).endswith("packet_mux.py"):
            # Sources with subtitles copy audio/subtitle packets in the
            # isolated packet-mux stage after the video encoder.
            kind = "mux"
        else:
            self.assertEqual(command[0], "fixture-encoder")
            self.worker.output_path.write_bytes(b"video" * 1024)
            kind = "encoder"
        process = FakeProcess(self.video_finished)
        self.processes[kind] = process
        return process

    def prepare_bundle(self, config, source_url, path, **kwargs):
        # Use the real shared spawn gate/process registry just like FFmpeg does.
        process = kwargs["spawn"](["fixture-subtitle-remux"], stdout=subprocess.DEVNULL)
        self.subtitle_started.set()
        try:
            while not self.subtitle_release.wait(.01):
                if kwargs["stop_event"].is_set():
                    raise InterruptedError("Subtitle preparation was cancelled")
            if self.bundle_failure:
                raise self.bundle_failure
            Path(path).write_bytes(b"complete ASS/PGS/font bundle")
            process.returncode = 0
            process.finished.set()
            return {"path": str(path), "timeBase": "source", "sourceStartSeconds": kwargs["source_start_seconds"], "tracks": [{"codec_name": "ass"}]}
        finally:
            if process.poll() is None:
                process.terminate()
            self.subtitle_cleanup.set()

    def start_video_with_blocked_bundle(self):
        self.worker.start()
        self.assertTrue(self.subtitle_started.wait(3), "Subtitle preparation did not start")
        self.assertTrue(self.video_running.wait(3), f"Video startup waited for the blocked subtitle producer: {self.worker.status}")
        self.assertFalse(self.subtitle_release.is_set())
        self.assertEqual(self.worker.status["subtitleState"], "preparing")
        self.assertFalse(self.worker.status["subtitleBundleReady"])

    def test_video_runs_and_finishes_before_complete_bundle_then_generation_completes(self):
        self.start_video_with_blocked_bundle()
        self.video_finished.set()
        self.assertTrue(self.video_eof.wait(3), "Video EOF waited for subtitles")
        self.assertEqual(self.worker.status["state"], "running")
        self.assertFalse(self.subtitle_cleanup.is_set())
        self.subtitle_release.set()
        self.worker._thread.join(timeout=3)
        self.assertFalse(self.worker._thread.is_alive())
        self.assertTrue(self.subtitle_cleanup.is_set())
        status = self.worker.status
        self.assertEqual((status["state"], status["subtitleState"]), ("complete", "ready"))
        self.assertTrue(status["subtitleBundleReady"])
        self.assertEqual(status["subtitleBundle"]["sourceStartSeconds"], 10)

    def test_cancel_stops_both_stages_and_cleans_up_bundle_thread(self):
        self.start_video_with_blocked_bundle()
        self.worker.stop()
        self.assertFalse(self.worker._thread.is_alive())
        self.assertFalse(self.worker._subtitle_thread.is_alive())
        self.assertTrue(self.subtitle_cleanup.is_set())
        self.assertEqual(set(self.processes), {"subtitles", "decoder", "encoder"})
        self.assertTrue(all(process.poll() is not None for process in self.processes.values()))
        self.assertTrue(self.processes["subtitles"].terminated)
        self.assertTrue(self.processes["encoder"].terminated)
        self.assertEqual(self.worker.status["state"], "stopped")
        self.assertFalse(self.worker.status["subtitleBundleReady"])
        with self.assertRaisesRegex(RuntimeError, "stopped"):
            self.worker._spawn(["late-subtitle-probe"])

    def test_subtitle_failure_is_scrubbed_and_video_continues_to_completion(self):
        sidecar = "http://127.0.0.1/sidecar/PRIVATE_CAPABILITY?api_key=SIDE_SECRET"
        self.worker.subtitle_urls = [sidecar]
        self.start_video_with_blocked_bundle()
        self.bundle_failure = RuntimeError(f"fixture full-file subtitle read failed: {self.worker.source_url} {sidecar}")
        self.subtitle_release.set()
        self.assertTrue(self.subtitle_failed.wait(3), "Subtitle failure was not reported")
        status = self.worker.status
        self.assertEqual((status["state"], status["subtitleState"]), ("running", "error"))
        self.assertIsNone(status.get("error"))
        self.assertIn("full-file subtitle read failed", status["subtitleError"])
        for secret in (self.worker.source_url, sidecar, "PRIVATE_CAPABILITY", "SIDE_SECRET"):
            self.assertNotIn(secret, status["subtitleError"])
        self.assertFalse(status["subtitleBundleReady"])
        self.assertIsNone(status["subtitleBundle"])
        self.assertFalse(status["videoComplete"])
        self.assertFalse(self.processes["encoder"].terminated)
        self.assertIsNone(self.processes["encoder"].poll())
        self.assertTrue(self.processes["subtitles"].terminated)
        self.assertTrue(self.subtitle_cleanup.is_set())
        # A failed bundle must not close the shared spawn gate for video or a
        # later probe; only explicit generation cancellation closes that gate.
        finished = threading.Event()
        finished.set()
        probe = FakeProcess(finished)
        self.processes["late-probe"] = probe
        with patch("worker.subprocess.Popen", return_value=probe):
            self.assertIs(self.worker._spawn(["fixture-late-probe"], stdout=subprocess.DEVNULL), probe)
        self.video_finished.set()
        self.worker._thread.join(timeout=3)
        self.assertFalse(self.worker._thread.is_alive())
        status = self.worker.status
        self.assertEqual((status["state"], status["subtitleState"]), ("complete", "error"))
        self.assertTrue(status["videoComplete"])
        self.assertIsNone(status.get("error"))

    def test_private_progress_snapshot_is_throttled_and_excludes_source_details(self):
        self.start_video_with_blocked_bundle()
        self.worker.set_flow_control(12, True)
        with patch("worker.time.monotonic", return_value=self.worker._diagnostic_time + 2):
            self.worker._update(encodedFrames=48, encodedSeconds=2, outputFps=24,
                                error="secret-source-token", streams=[{"url": self.worker.source_url}])
        path = self.root / "worker-status.json"
        encoded = path.read_text()
        snapshot = json.loads(encoded)
        self.assertEqual((snapshot["encodedFrames"], snapshot["outputFps"]), (48, 24))
        self.assertEqual(snapshot["playbackPositionSeconds"], 12)
        self.assertTrue(snapshot["playbackPaused"])
        self.assertEqual(snapshot["bytesReady"], self.worker.output_path.stat().st_size)
        self.assertNotIn(self.worker.source_url, encoded)
        self.assertNotIn("secret-source-token", encoded)
        self.assertFalse((self.root / "worker-status.partial.json").exists())
        self.worker._update(encodedFrames=49)
        self.assertEqual(path.read_text(), encoded)


if __name__ == "__main__":
    unittest.main()
