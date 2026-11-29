# Android P010 hardware decoder patch

The official mpv-android 2026-09-17 ARM64 bundle contains FFmpeg
`N-126627-g094a2f8a2a` / libavcodec `63.13.100`. Its MediaCodec copy path
negotiated eight-bit `yuv420p` on the SM-X920 when decoding Main10, even though
Android's MediaCodec diagnostic returned exact P010 samples. The exact RGB
transport must reject that loss of precision.

This directory builds a replacement **libavcodec.so only**, from that exact
[official FFmpeg commit](https://github.com/FFmpeg/FFmpeg/tree/094a2f8a2a).
Other official player libraries are retained. The source patch:

- requests Android `COLOR_FormatYUVP010` (54) for HEVC Main10 byte-buffer output;
- maps it to FFmpeg `AV_PIX_FMT_P010LE`;
- copies padded Y and interleaved UV rows as unchanged 16-bit words;
- validates row widths, offsets, heights and buffer bounds before copying;
- requests a 16 MiB input packet buffer for lossless HEVC frames.

P010 is Android's [16-bit semiplanar storage for ten-bit YUV420 samples](https://developer.android.com/reference/android/media/MediaCodecInfo.CodecCapabilities#COLOR_FormatYUVP010).
The low six bits are zero. The patch applies no range, matrix, chroma or bit-depth
conversion. Atlas reconstruction uses the untouched luma codes.

`build-dav1d.ps1` cross-builds matching upstream dav1d `362bc113` into `prefix`.
`build.sh` uses NDK 28.2.13676358 and project-local MSYS GNU Make/pkgconf. Git Bash
is required; 8.3 paths avoid FFmpeg's unsupported spaces in source paths. All
temporary files and caches stay in this project. The configuration retains
AV1/dav1d, Opus, zlib and PNG support. These sources remain covered by their
upstream licenses; FFmpeg's configuration is GPL version 3 or later.

Run `check-abi.py` after stripping the output into `full-libs/libavcodec.so`.
It checks the exported symbols required by all ten original player libraries and
checks that the replacement's avutil/swresample imports exist in the original
libraries. Native LOAD segments must remain aligned to 16 KiB.

## Device verification

The display-free physical SM-X920 check passed: all 4,147,200 canonical bytes
from 24 all-code frames matched, SHA256
`947a2a2280f00097417d4ad145f4e0863b067b444c74f1460d20fb312e93116c`.
V2's compact carrier also passed all 2,073,600 canonical bytes from 24 frames,
SHA256 `bb38d344032c4154fbdd532f39f8bb8c07959924ad406608367b74bd58ca2bda`.
The same libmpv path reported `mediacodec-copy` and P010. Its native V2 General
fixture, `5920 x 1664`, decoded 144 frames in 5.151291 seconds (27.954 fps),
without display or network delivery. Evidence is in
`../../.private/p010-device-proof/`. Candidate 9006 and the source `jniLibs` now
contain the verified patch; the official decoder backup and existing release
APK are preserved. These proofs do not establish Android display rendering or
complete network playback.

`../../research/android-probe/build-p010-dump.ps1` builds the diagnostic runner.
For an explicitly selected current ADB transport, place it and an isolated copy
of the official libraries under `/data/local/tmp`. Replace only that isolated
copy's `libavcodec.so`, then run:

```text
LD_LIBRARY_PATH=/data/local/tmp/jf-mpv-probe/arm64-v8a \
 /data/local/tmp/jf-mpv-probe/ffmpeg_p010_dump \
 /data/local/tmp/jf-mpv-probe/arm64-v8a \
 /data/local/tmp/jf-mpv-probe/all-codes-atlas.mkv \
 /data/local/tmp/jf-mpv-probe/decoded-atlas.yuv420p10le
```

The runner uses `hevc_mediacodec` with NDK MediaCodec and refuses an eight-bit
frame. It prints per-frame and aggregate SHA256 hashes of canonical planar
`yuv420p10le` samples, plus the decoded format and whether all P010 low bits are
zero. Pull the raw file and compare it byte-for-byte with
`.private/atlas-proof-p1/decoded-atlas.yuv420p10le` (24 all-code frames). Then use
the existing `mpv_decode_bench` to confirm `mediacodec-copy` P010 and measure a
full-resolution native atlas. These checks do not open UI, use a Surface or
interact with the lock screen. Actual shader rendering still needs a separate
unlocked-tablet check.
