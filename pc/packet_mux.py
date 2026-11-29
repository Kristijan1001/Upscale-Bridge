"""Isolated packet muxer for processed video plus copied sparse source tracks.

Workers with a selected subtitle launch ``packet_mux.py --job private.json``.
The job carries source capabilities; stdin carries video-only Matroska. Native
FFmpeg libraries remain inside this child process, never inside MPV or the tray.
"""
from collections import deque
from fractions import Fraction
import argparse
import json
from pathlib import Path
import sys
import threading
import time


class SourcePackets:
    """One demux owner, bounded packets, and continuous-media coverage."""
    def __init__(self, av, url, origin, audio_index=-1, subtitle_index=-1,
                 external=False, include_attachments=False, read_ahead=8, max_bytes=32 * 1024 ** 2):
        self.av, self.url, self.origin = av, url, origin
        self.audio_index, self.subtitle_index = audio_index, subtitle_index
        self.external = external
        self.include_attachments = include_attachments
        self.read_ahead = max(1., min(30., float(read_ahead)))
        self.max_bytes = max(1024 ** 2, min(256 * 1024 ** 2, int(max_bytes)))
        self.condition = threading.Condition()
        self.ready = threading.Event()
        self.stopped = False
        self.eof = False
        self.error = None
        self.streams, self.attachments = [], []
        self.pending = deque()
        self.pending_bytes = 0
        self.coverage = float('-inf')
        self.video_position = 0.
        self.has_continuous_media = False
        self.thread = threading.Thread(target=self._run, name='copied-source-demux', daemon=True)
        self.thread.start()

    def _run(self):
        container = None
        try:
            container = self.av.open(self.url, options={'analyzeduration': '100000', 'probesize': '1048576'}, timeout=(30, 30))
            if self.external:
                self.streams = list(container.streams.subtitles[:1])
                if not self.streams:
                    raise ValueError('External subtitle input has no subtitle track')
                clock_indices = set()
            else:
                self.streams = [s for s in container.streams if
                                (s.type == 'audio' and s.index == self.audio_index) or
                                (s.type == 'subtitle' and s.index == self.subtitle_index)]
                expected = int(self.audio_index >= 0) + int(self.subtitle_index >= 0)
                if len(self.streams) != expected:
                    raise ValueError('Selected source tracks no longer exist')
                self.attachments = list(container.streams.attachments) if self.subtitle_index >= 0 or self.include_attachments else []
                clock_indices = {s.index for s in container.streams.video}
                clock_indices.update(s.index for s in self.streams if s.type == 'audio')
                self.has_continuous_media = bool(clock_indices)
            selected = {s.index: s for s in self.streams}
            self.ready.set()
            if self.origin > 0 and not self.external:
                container.seek(round(self.origin * self.av.time_base), backward=True, any_frame=False)
            for packet in container.demux():
                with self.condition:
                    while not self.stopped and (
                        self.pending_bytes >= self.max_bytes or len(self.pending) >= 4096 or
                        self.has_continuous_media and self.coverage >= self.video_position + self.read_ahead
                    ):
                        self.condition.wait(.1)
                    if self.stopped:
                        return
                if packet.pts is None and packet.dts is None:
                    continue
                stamp = packet.pts if packet.pts is not None else packet.dts
                seconds = Fraction(stamp) * packet.time_base
                end = seconds + Fraction(packet.duration or 0) * packet.time_base
                with self.condition:
                    if packet.stream.index in clock_indices:
                        self.coverage = max(self.coverage, float(end - self.origin))
                    if packet.stream.index in selected:
                        if packet.stream.type == 'audio' and seconds < self.origin:
                            self.condition.notify_all()
                            continue
                        if packet.stream.type == 'subtitle' and end < self.origin:
                            self.condition.notify_all()
                            continue
                        shift = round(self.origin / packet.time_base)
                        if packet.pts is not None: packet.pts -= shift
                        if packet.dts is not None: packet.dts -= shift
                        # Matroska's muxer clamps negative subtitle timestamps.
                        # Keep the established stream clock, but clip an active
                        # cue's duration too so it still ends at the right time.
                        # ASS animation preroll remains a documented limitation.
                        if packet.stream.type == 'subtitle' and packet.pts is not None and packet.pts < 0:
                            packet.duration = max(0, (packet.duration or 0) + packet.pts)
                            packet.pts = 0
                            if packet.dts is not None: packet.dts = max(0, packet.dts)
                        self.pending.append((packet, float(seconds - self.origin)))
                        self.pending_bytes += packet.size
                    self.condition.notify_all()
            with self.condition:
                self.eof = True
                self.condition.notify_all()
            # Templates and packet stream references remain valid while muxing.
            with self.condition:
                while not self.stopped:
                    self.condition.wait(.1)
        except Exception as error:
            with self.condition:
                self.error = error
                self.eof = True
                self.ready.set()
                self.condition.notify_all()
        finally:
            if container is not None:
                container.close()

    def wait_ready(self):
        if not self.ready.wait(35):
            raise TimeoutError('Source header did not arrive')
        if self.error is not None:
            raise RuntimeError('Source header failed') from self.error

    def collect_until(self, timestamp, require_coverage=True):
        """Wait for ordinary audio/video coverage, never for a future cue."""
        result = []
        deadline = time.monotonic() + 35
        with self.condition:
            self.video_position = max(self.video_position, timestamp)
            self.condition.notify_all()
            while True:
                if self.error is not None:
                    raise RuntimeError('Source packet reader failed') from self.error
                remaining = deque()
                while self.pending:
                    packet, stamp = self.pending.popleft()
                    if stamp <= timestamp:
                        self.pending_bytes -= packet.size
                        result.append(packet)
                    else:
                        remaining.append((packet, stamp))
                self.pending = remaining
                self.condition.notify_all()
                if (self.eof or not require_coverage or not self.has_continuous_media or
                        self.coverage >= timestamp):
                    return result
                if time.monotonic() >= deadline:
                    raise TimeoutError('Source media coverage did not advance')
                self.condition.wait(.1)

    def stop(self):
        with self.condition:
            self.stopped = True
            self.pending.clear()
            self.pending_bytes = 0
            self.condition.notify_all()
        # Do not close an AVFormatContext from a different native read thread.
        # A blocked reader is isolated in this child and dies with the process.
        self.thread.join(timeout=.5)


class StreamInput:
    """Expose a pipe as read-only AVIO; inherited Windows stdin may claim seeking."""
    def __init__(self, stream): self.stream = stream
    def read(self, size=-1):
        reader = getattr(self.stream, 'read1', self.stream.read)
        return reader(size)
    def readable(self): return True
    def seekable(self): return False


def run(job, video_input=None):
    runtime = Path(job.get('pyav_path') or Path(__file__).with_name('vendor') / 'pyav')
    sys.path.insert(0, str(runtime.resolve()))
    import av
    av.logging.set_level(av.logging.PANIC)
    origin = Fraction(str(job.get('source_start_seconds', 0))) + Fraction(str(job.get('start_seconds', 0)))
    audio_index = job.get('audio_stream_index')
    subtitle_index = job.get('subtitle_stream_index')
    audio_index = -1 if audio_index is None else int(audio_index)
    subtitle_index = -1 if subtitle_index is None else int(subtitle_index)
    subtitle_url = job.get('subtitle_url')
    source = SourcePackets(av, job['source_url'], origin, audio_index,
                           -1 if subtitle_url else subtitle_index, include_attachments=bool(subtitle_url),
                           read_ahead=job.get('source_read_ahead_seconds', 8),
                           max_bytes=job.get('queue_max_bytes', 32 * 1024 ** 2))
    readers = [source]
    if subtitle_url:
        readers.append(SourcePackets(av, subtitle_url, Fraction(str(job.get('start_seconds', 0))), external=True,
                                     max_bytes=job.get('queue_max_bytes', 32 * 1024 ** 2)))
    encoded = output = None
    count, tail = 0, Fraction(0)
    started = last_report = time.monotonic()
    limit = job.get('output_duration_seconds')
    try:
        for reader in readers: reader.wait_ready()
        encoded = av.open(StreamInput(video_input if video_input is not None else sys.stdin.buffer),
                          format='matroska', options={'analyzeduration': '100000', 'probesize': '32768'})
        output = av.open(str(job['output_path']), 'w', format='matroska', options={
            'max_interleave_delta': '250000', 'flush_packets': '1',
            'cluster_time_limit': '250', 'cluster_size_limit': '2097152',
            'live': '1', 'avoid_negative_ts': 'disabled'})
        video_stream = encoded.streams.video[0]
        target_video = output.add_stream_from_template(video_stream, opaque=True)
        target_video.disposition = video_stream.disposition
        target_video.metadata.update({k: v for k, v in video_stream.metadata.items() if k.upper() != 'DURATION'})
        mapping = {}
        for reader in readers:
            mapping[reader] = {}
            for stream in reader.streams + reader.attachments:
                target = output.add_stream_from_template(stream, opaque=True)
                target.metadata.update({k: v for k, v in stream.metadata.items() if k.upper() != 'DURATION'})
                target.disposition = stream.disposition
                if stream.type in ('audio', 'subtitle'):
                    target.disposition |= av.stream.Disposition.default
                mapping[reader][stream.index] = target
        output.start_encoding()

        def copy_packets(reader, cutoff):
            for copied in reader.collect_until(cutoff):
                copied.stream = mapping[reader][copied.stream.index]
                output.mux_one(copied)

        for packet in encoded.demux(video_stream):
            if packet.pts is None and packet.dts is None: continue
            stamp = packet.pts if packet.pts is not None else packet.dts
            seconds = Fraction(stamp) * packet.time_base
            if limit is not None and seconds >= Fraction(str(limit)): break
            end = seconds + Fraction(packet.duration or 0) * packet.time_base
            if end <= seconds:
                rate = video_stream.average_rate or video_stream.base_rate
                end = seconds + (Fraction(1, 1) / rate if rate else Fraction(1, 24))
            for reader in readers: copy_packets(reader, float(end))
            packet.stream = target_video
            output.mux_one(packet)
            count += 1
            tail = max(tail, end)
            now = time.monotonic()
            if count == 1 or now - last_report >= .25:
                print(f'frame={count}\nout_time_us={round(tail * 1000000)}\nfps={count / max(now-started, .001):.3f}\nprogress=continue', flush=True)
                last_report = now
        for reader in readers: copy_packets(reader, float(tail))
        output.close(); output = None
        print(f'frame={count}\nout_time_us={round(tail * 1000000)}\nprogress=end', flush=True)
    finally:
        if output is not None: output.close()
        if encoded is not None: encoded.close()
        for reader in readers: reader.stop()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--job', required=True, type=Path)
    arguments = parser.parse_args()
    try:
        job = json.loads(arguments.job.read_text(encoding='utf-8-sig'))
        run(job)
        return 0
    except BaseException as error:
        # Source capabilities never appear in child stderr or process arguments.
        print(f'Packet mux failed: {type(error).__name__}', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

