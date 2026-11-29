"""Render the repository's simple vector mark into a Windows multi-size ICO.

Only the Python standard library is used; this is an asset build step, not a
launcher dependency. Coordinates and colors mirror assets/upscale-bridge.svg.
"""
from pathlib import Path
import struct
import zlib

ROOT = Path(__file__).resolve().parents[1]
SEGMENTS = [(20, 27, 20, 20), (20, 20, 27, 20), (37, 20, 44, 20), (44, 20, 44, 27),
            (44, 37, 44, 44), (44, 44, 37, 44), (27, 44, 20, 44), (20, 44, 20, 37)]


def pixel(x, y):
    cx, cy = min(45, max(19, x)), min(45, max(19, y))
    if (x - cx) ** 2 + (y - cy) ** 2 > 15 ** 2:
        return 0, 0, 0, 0
    amount = min(1, max(0, (y - 4) / 56))
    color = tuple(round(a + (b - a) * amount) for a, b in zip((32, 57, 83), (12, 23, 40)))
    for ax, ay, bx, by in SEGMENTS:
        t = max(0, min(1, ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / ((bx - ax) ** 2 + (by - ay) ** 2)))
        if (x - ax - t * (bx - ax)) ** 2 + (y - ay - t * (by - ay)) ** 2 <= 1.5 ** 2:
            color = 114, 202, 255
            break
    if 28 <= x <= 40 and abs(y - 32) <= (40 - x) * 7 / 12:
        color = 154, 244, 220
    return *color, 255


def png(size):
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            samples = [pixel((x + dx) * 64 / size, (y + dy) * 64 / size) for dx in (.25, .75) for dy in (.25, .75)]
            alpha = sum(p[3] for p in samples)
            rows.extend(round(sum(p[c] * p[3] for p in samples) / alpha) if alpha else 0 for c in range(3))
            rows.append(round(alpha / 4))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b"")


def main():
    sizes = (16, 20, 24, 32, 40, 48, 64, 128, 256)
    images = [png(size) for size in sizes]
    directory = bytearray(struct.pack("<HHH", 0, 1, len(images)))
    offset = 6 + 16 * len(images)
    for size, data in zip(sizes, images):
        directory.extend(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    target = ROOT / "assets" / "upscale-bridge.ico"
    target.write_bytes(bytes(directory) + b"".join(images))
    print(f"Built {target.name}: {len(images)} icon sizes, {target.stat().st_size} bytes")


if __name__ == "__main__":
    main()
