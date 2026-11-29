"""Prove sparse reclamation on a NEW synthetic project file only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sparse_cache import MiB, SparseCache


def digest_range(path, start, length):
    value = hashlib.sha256()
    with path.open("rb", buffering=0) as stream:
        stream.seek(start)
        while length:
            data = stream.read(min(MiB, length))
            if not data:
                raise EOFError("Synthetic cache ended unexpectedly")
            value.update(data)
            length -= len(data)
    return value.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    path = (args.output / ("synthetic-" + uuid.uuid4().hex + ".bin")).resolve()
    header, discarded, retention, unconsumed = 16 * MiB, 64 * MiB, 64 * MiB, 16 * MiB
    total = header + discarded + retention + unconsumed
    # Random within each 1MiB block avoids filesystem compression making the
    # initial allocation tiny and invalidating the physical-reclamation proof.
    pattern = os.urandom(MiB)
    with path.open("xb", buffering=0) as writer:
        for _ in range(total // MiB):
            writer.write(pattern)
        os.fsync(writer.fileno())
    cache = SparseCache(path, header_bytes=header, retain_bytes=retention)
    before = cache.allocated_size()
    protected_start = header + discarded
    header_before = digest_range(path, 0, header)
    tail_before = digest_range(path, protected_start, total - protected_start)
    # Keep a writer and reader open while the helper opens its shared handle.
    with path.open("r+b", buffering=0) as writer, path.open("rb", buffering=0) as reader:
        boundary = cache.reclaim(header + discarded + retention)
        after = cache.allocated_size()
        header_after = digest_range(path, 0, header)
        tail_after = digest_range(path, protected_start, total - protected_start)
        logical_after = path.stat().st_size
        reader.seek(header)
        zeroed = True
        remaining = discarded
        while remaining:
            data = reader.read(min(MiB, remaining))
            zeroed = zeroed and data == bytes(len(data))
            remaining -= len(data)
        writer.seek(0, os.SEEK_END)
        writer.write(pattern)
        os.fsync(writer.fileno())
    report = {"file": str(path), "supported": cache.supported, "lastError": cache.last_error, "allocationIsPhysical": cache.allocation_is_physical, "headerBytes": header, "retainBytes": retention, "consumedOffset": header + discarded + retention, "evictedBefore": boundary, "logicalBytesBefore": total, "logicalBytesAfterReclaim": logical_after, "allocatedBytesBefore": before, "allocatedBytesAfterReclaim": after, "bytesReclaimed": before - after, "headerUnchanged": header_before == header_after, "entireRetainedAndUnconsumedTailUnchanged": tail_before == tail_after, "discardedRegionZeroed": zeroed, "writerAppendStillWorks": path.stat().st_size == total + MiB, "evictedRangeRejected": cache.overlaps_evicted(header, boundary), "headerRangeAllowed": not cache.overlaps_evicted(0, header), "unconsumedRangeAllowed": not cache.overlaps_evicted(boundary, total)}
    report["passed"] = cache.supported and cache.allocation_is_physical and boundary == header + discarded and total == logical_after and before - after >= discarded and all(report[key] for key in ("headerUnchanged", "entireRetainedAndUnconsumedTailUnchanged", "discardedRegionZeroed", "writerAppendStillWorks", "evictedRangeRejected", "headerRangeAllowed", "unconsumedRangeAllowed"))
    (args.output / "proof.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
