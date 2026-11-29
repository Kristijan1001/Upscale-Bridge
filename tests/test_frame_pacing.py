"""No media: frame backpressure, cancellation, full raster and local pipe I/O."""
import hashlib
import io
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pc"))
from worker import Worker, _processed_dimensions


class ShortReader(io.BytesIO):
    def read(self, size=-1):
        return super().read(min(size, 3))


class ShortWriter:
    def __init__(self):
        self.output = bytearray()
        self.closed = False

    def write(self, value):
        count = min(2, len(value))
        self.output.extend(value[:count])
        return count

    def close(self):
        self.closed = True


class FramePacingTests(unittest.TestCase):
    def worker(self, **settings):
        return Worker({"mpv_root": str(Path(__file__).parent), **settings}, "reference",
                      "http://127.0.0.1/source/opaque/0", "unused.mkv", start_seconds=7)

    def test_partial_reads_and_writes_preserve_every_byte_and_exact_eof(self):
        worker = self.worker()
        source, sink = ShortReader(bytes(range(24))), ShortWriter()
        worker._pump_frames(source, sink, 8, 24)
        self.assertEqual(sink.output, bytes(range(24)))
        self.assertTrue(source.closed and sink.closed)
        self.assertIsNone(worker._pump_error)
        self.assertEqual(worker.status["producerFramesSent"], 3)

    def test_reusable_pipe_buffer_preserves_short_reads_and_frame_boundaries(self):
        class IntoReader:
            def __init__(self, data):
                self.data = memoryview(data)
                self.buffers = set()
                self.closed = False
            def readinto(self, target):
                self.buffers.add(id(target.obj))
                count = min(3, len(target), len(self.data))
                target[:count] = self.data[:count]
                self.data = self.data[count:]
                return count
            def close(self): self.closed = True
        payload = bytes(range(80))
        worker = self.worker()
        source, sink = IntoReader(payload), ShortWriter()
        worker._pump_frames(source, sink, 8, 24)
        self.assertEqual(sink.output, payload)
        self.assertEqual(len(source.buffers), 1)
        self.assertEqual(worker.status["producerFramesSent"], 10)
        self.assertIsNone(worker._pump_error)
        self.assertTrue(source.closed and sink.closed)

    def test_partial_final_frame_is_an_error_and_is_never_padded(self):
        worker = self.worker()
        sink = ShortWriter()
        worker._pump_frames(ShortReader(bytes(range(11))), sink, 8, 24)
        self.assertEqual(sink.output, bytes(range(11)))
        self.assertRegex(str(worker._pump_error), "partial video frame")
        self.assertEqual(worker.status["producerFramesSent"], 1)

    def test_buffering_and_stale_observations_do_not_invent_played_time(self):
        worker = self.worker(render_ahead_seconds=4)
        with patch("worker.time.monotonic", return_value=100):
            worker.set_flow_control(17, False, True)
        _, elapsed, _, age, _ = worker._frame_budget(0, 24, 120)
        self.assertEqual((elapsed, age), (10, 20))
        with patch("worker.time.monotonic", return_value=100):
            worker.set_flow_control(17, False, False)
        self.assertEqual(worker._frame_budget(0, 24, 105)[1], 15)
        self.assertEqual(worker._frame_budget(0, 24, 120)[1], 20)
        self.assertEqual(worker._frame_budget(0, 24, 150)[1], 20)
        self.assertTrue(worker._frame_budget(24 * 24, 24, 150)[4])

    def test_sixteen_second_default_keeps_per_frame_demand_deadlines(self):
        worker = self.worker()
        self.assertEqual(worker.status["renderAheadTargetSeconds"], 16)
        self.assertEqual(worker._frame_budget(383, 24)[0], 0)
        self.assertAlmostEqual(worker._frame_budget(384, 24)[0], 1 / 24)
        self.assertEqual(worker.status["pausedRenderAheadTargetSeconds"], 2)

    def test_reserve_changes_update_current_clock_without_restarting_stream(self):
        worker = self.worker()
        with patch("worker.time.monotonic", return_value=100):
            worker.set_flow_control(17, False, False)
        worker.set_render_reserve(24)
        self.assertEqual(worker.status["activeRenderTargetSeconds"], 24)
        self.assertEqual(worker._frame_budget(0, 24, 105)[1:3], (15, 24))
        self.assertTrue(worker._flow_event.is_set())
        self.assertIsNone(worker._thread)
        worker.set_flow_control(17, True)
        worker.set_render_reserve(12)
        self.assertEqual(worker.status["renderAheadTargetSeconds"], 12)
        self.assertEqual(worker.status["activeRenderTargetSeconds"], 2)
        self.assertEqual(worker._frame_budget(0, 24)[2], 2)
        for value in (True, float("inf"), 1, 121):
            with self.subTest(value=value), self.assertRaises(ValueError):
                worker.set_render_reserve(value)
        self.assertEqual(worker.status["renderAheadTargetSeconds"], 12)

    def test_cancel_during_demand_wait_does_not_read_a_frame(self):
        worker = self.worker(paused_buffer_seconds=0)
        worker.set_flow_control(7, True)
        source, sink = ShortReader(bytes(range(8))), ShortWriter()
        entered = threading.Event()
        original = worker._frame_budget

        def budget(*args, **kwargs):
            entered.set()
            return original(*args, **kwargs)

        with patch.object(worker, "_frame_budget", side_effect=budget):
            thread = threading.Thread(target=worker._pump_frames, args=(source, sink, 8, 24))
            thread.start()
            self.assertTrue(entered.wait(.5))
            worker._stop.set()
            worker._flow_event.set()
            thread.join(.5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(sink.output, b"")
        self.assertIsNone(worker._pump_error)

    def test_full_recipe_raster_and_strict_carrier_hardware_rejection(self):
        self.assertEqual(_processed_dimensions(3840, 2160)["width"], 3840)
        strict = _processed_dimensions(3840, 2160, rgb_atlas=True, rgb_planes=True)
        self.assertEqual((strict["encodedWidth"], strict["encodedHeight"]), (7680, 2160))
        with self.assertRaisesRegex(ValueError, "15360x4320.*not downscaled"):
            _processed_dimensions(7680, 4320, rgb_atlas=True, rgb_planes=True)
        with self.assertRaisesRegex(ValueError, "even dimensions"):
            _processed_dimensions(3839, 2160)

    def test_actual_child_pipe_preserves_multiple_large_chunks(self):
        worker = self.worker()
        payload = bytes(range(256)) * (8 * 1024)
        process = worker._spawn([sys.executable, "-B", "-c",
                                 "import hashlib,sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for _ in range(4):
                view = memoryview(payload)
                while view:
                    view = view[process.stdin.write(view):]
            process.stdin.close()
            actual = process.stdout.read().decode().strip()
            self.assertEqual(process.wait(timeout=3), 0)
            self.assertEqual(actual, hashlib.sha256(payload * 4).hexdigest())
        finally:
            worker.stop()
            process.stdout.close()
            process.stderr.close()


if __name__ == "__main__":
    unittest.main()
