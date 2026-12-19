# LSFG 3.1 and LSFG 4

Both versions are read from the owner's installed `Lossless.dll`. LSFG 4 needs
Lossless Scaling 3.3 or newer. Since 3.3 the DLL holds Direct3D bytecode only, so
`shared/lsfg_dxbc.c` translates it to SPIR-V in memory; older DLLs still work.
`shared/lsfg4_graph.c` lists the LSFG 4 passes for any video size. The mpv tree
uses copies of both files; change them here first.

`jub_lsfg_pipe.exe --lsfg 4`, `lsfg_host_create_algorithm(..., LSFG_HOST_LSFG_4,
...)` (host ABI 3) and `interpolate(clip, 2, version="4")` select LSFG 4. Everything
defaults to 3.1 at this level; the Bridge catalog and the player menu offer both.

# Bridge (PC-assisted tablet frame generation) - 11 November 2026

The tablet gets LSFG from the PC: pick **LSFG 4** or **LSFG 3.1**, x2 / x3 / x4, under
Motion smoothing in the add-on chain, normally together with an upscaler such
as General. In High quality the worker runs

`MPV (VS upscalers) -> FFmpeg libplacebo (GLSL) -> jub_lsfg_pipe.exe -> NVENC`

`jub_lsfg_pipe.exe` (`lsfg_pipe.cpp`, built next to the DLL and copied to
`pc/native/`) reads raw yuv420p10le BT.709 limited frames, passes originals
through byte-exact, inserts multiplier-1 generated frames after each original,
and repeats the last original at EOF so output = multiplier x input frames.
Colour conversion is multithreaded AVX2/F16C on the CPU; generation is the same
host as below. Exit 5 = its consumer closed the pipe (encoder `-t`), which the
worker does not treat as a failure. Exact-RGB transports keep the VapourSynth
adapter before the shaders.

Host ABI 2 (old entry points unchanged): `lsfg_host_process_planar_sequential`
skips re-uploading a previous frame that is still on the GPU, and
`lsfg_host_process_staged` lets a caller convert straight into staging memory.
Staging/unpacking are row-parallel. The VS adapter now also keeps pairs in
order: VS runs ModifyFrame callbacks one at a time, so a pair that arrives
early generates the skipped pairs from extra earlier-frame inputs instead of
resetting the optical-flow history.

# Current desktop path

Normal PlayKit MPV now uses the GPU-resident renderer implementation described
in [the current integration notes](../../../LOCAL_LSFG.md). The menu prefers
that native path and does not add a VapourSynth LSFG filter to it. The CPU-staged
adapter below is retained as a compatibility implementation for an unmodified
MPV executable; it is not the current normal-player path.

# LSFG 3.1 inside desktop PlayKit MPV

Open **Frame Interpolation > LSFG 3.1** in the desktop MPV menu after reopening
MPV. Choose **x1** to disable this filter, or **x2 / x3 / x4** for generated video
frames. At 23.976 fps those modes produce 47.952 / 71.928 / 95.904 fps. Selecting
another LSFG mode replaces the previous LSFG filter. x1 removes only LSFG;
other selected PlayKit filters remain active.

This is a VapourSynth video filter inside the existing MPV executable. It does
not capture a desktop window, interpolate subtitles/OSD, or replace MPV. Both
upscaling and interpolation consume GPU resources; no real-time guarantee is
made for every combined 4K/8K recipe. The current video adapter supports SDR
CFR RGB/YUV inputs; HDR is rejected explicitly. It keeps the source raster and
format. Original frames are preserved; generated frames use float16 RGB GPU
staging before conversion back to the source matrix/range and bit depth.

The host uses shaders from the user's owned installation at:
`C:\Program Files (x86)\Steam\steamapps\common\Lossless Scaling\Lossless.dll`.
`LosslessScaling.dll` is the managed app component; `Lossless.dll` contains the
required shaders. No proprietary DLL or shader bytes are copied into this
package. Set the `JUB_LSFG_DLL` environment variable for a different installation.

The Windows backend is GPL-3.0-or-later source from
[56TR/lsfg-vk-windows](https://github.com/56TR/lsfg-vk-windows), informed by the
[LSFG-Android project](https://github.com/FrankBarretta/LSFG-Android).
The complete local source and changes are retained under the Bridge workspace:
`pc/native/lsfg` and `research/lsfg-vk-windows`.
See `UPSTREAM_PATCHES.md` for the exact upstream commit and four correctness fixes.

Build locally with `pc/native/lsfg/build.ps1`; deploy with
`tools/install-lsfg-playkit.ps1`. The installer backs up existing menu files
and any previous LSFG assets. It leaves the original MPV binary and existing
RIFE/preset entries intact. The Bridge streaming catalog does not expose the
desktop-only Lua actions yet: this delivery implements LSFG on desktop first.

Bounded validation: x1 bypass, x2/x3/x4 generated pixels/FPS/frame counts, source
frame identity, float16 output validity and discontinuity requests were checked
through the real GPU host and production VS adapter. Actual PlayKit MPV also
executed the Lua x3 selection and produced 18 processed frames from a 14-frame
256x192 ten-bit fixture. A subsequent 1920x1080 RGBH quality x2 latency sample on
the RTX 5080 measured 9.55 ms per warm source pair after the readback-memory fix,
compared with 712.23 ms before it; the 23.976 fps source-pair budget is 41.71 ms.
This is a short integration/throughput sample, not a full-episode or combined
upscaler benchmark.

For a bounded diagnostic capture, set `JUB_LSFG_DIAGNOSTICS=1` before starting
the process. `_Host.timings()` returns cumulative stage times in nanoseconds,
processed-pair/reset/warmup counters, and upload/readback Vulkan memory flags.
Normal playback does not log these values or run the timing clocks. Readback
must prefer CPU-cached coherent memory; uncached GPU/BAR mappings are unsuitable
for planar component reads. Where a device lacks a cached coherent memory type,
the host first copies the contiguous mapping to ordinary CPU memory.

Color flicker correction (24 October 2026): VapourSynth's `_ColorRange` frame
property uses 0 for full and 1 for limited; the resizer's numeric range argument
uses the opposite order. The adapter now uses named output ranges. Originals
and generated phases keep the same levels and range metadata. The previous
mapping reproduced the regression on the first generated limited-range frame.
`tools/verify_lsfg_visual.py` checks 8/10-bit full/limited stationary patches at
x2/x3/x4, unchanged originals, stable color metadata, and forward motion phases.
Flat-patch quantization error is at most one code; the moving fixture's maximum
phase-position error is below 0.13 pixels. Actual MPV x3 raw output also checks
stationary interior brightness (`tools/verify_lsfg_mpv.py --static`). These
fixtures do not establish artifact-free interpolation for every real scene.
