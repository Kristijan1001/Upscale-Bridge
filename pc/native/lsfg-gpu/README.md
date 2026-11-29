# GPU-resident desktop MPV LSFG candidate

The candidate integrates LSFG into `vo_gpu_next`, after MPV has rendered its
source frame and selected GLSL processing to a GPU texture, before presentation.
There is no frame-sized CPU download/repack/upload in this adapter. The existing
VapourSynth LSFG adapter remains available as explicit compatibility fallback.
Normal VapourSynth upscaling still uses its existing CPU video-filter boundary;
this renderer integration removes the additional LSFG CPU staging boundary.

Source: `research/mpv-lsfg-vk`, pinned to ArcheyChen commit
`edbea2775` plus the local changes shown by `git diff`. This is a patched MPV
executable; upstream MPV's Lua/C client API does not expose the active
`gpu-next` GPU texture chain as an in-process filter plugin interface.
The libmpv rendering API's OpenGL framebuffer interface would require a new
host player and would not retrofit a GPU hook into the existing MPV executable.

Local corrections to the research fork:

- Derive x2/x3/x4 phase from the source media clock and multiplier. Repeated
  display refreshes, OSD redraws, and changing refresh rates do not cycle phase.
- Cache the current and upcoming fully processed source textures by source-frame
  ID. Do not overwrite the pair between its generated phases. Find the actual
  source frame in libplacebo history using media PTS rather than array position.
- Run alpha/beta temporal prepass once per actual source pair. Reuse its history
  for every generated phase, with initial history primed from the first source
  after starting, seeking, or dropping a source pair.
- Keep full source raster (`lsfg-processing-res=video`), flow=1.0 and quality
  mode. Work textures are at least RGBA16F, preserving higher floating-point
  renderer precision where needed; there is no 8-bit texture fallback.
- Describe intermediate images as normalized full-range RGB. Do not carry an
  integer swapchain's packing/range into float intermediates, or infer HDR
  signaling solely because a texture uses floating-point precision.
- SDR sources work on both SDR and HDR desktop targets. For HDR output, keep
  source-gamut/transfer SDR work RGB, then use libplacebo to apply the unchanged
  actual display color mapping, ICC/global LUT and dithering after LSFG. This
  does not force the Windows desktop to SDR. Actual HDR source interpolation
  and custom target-dependent OUTPUT-stage hooks remain explicitly unsupported.
- Keep subtitles and OSD out of LSFG optical flow; composite them at presentation.

`lsfg-multiplier=display` (25 October 2026) uses the continuous refresh
position as the LSFG timestamp (`mp_lsfg_display_phase`, 1/1024 steps), giving
one image per refresh with even motion on any refresh rate. The elapsed refresh
clock now starts credit half a refresh in so present-time noise cannot become
0/2-refresh repeat/skip pairs. See `LOCAL_LSFG.md` and `verify_match_display.py`.

Native options are `lsfg-enable`, `lsfg-multiplier=2|3|4|display`,
`lsfg-processing-res=video|display`, `lsfg-flow-scale=1.0`,
`lsfg-performance-mode=quality`, `lsfg-strict=yes`, and `lsfg-dll-path`.
`video` preserves the input's processed raster. `display` is an explicit
alternative and may reduce an 8K source to the window raster; it is not selected
by the Bridge menu. Use `video-sync=display-resample`, `interpolation=no`,
`vo=gpu-next`. Physical display refresh still caps visible output frequency.
The model reads shader resources at runtime from the user's owned `Lossless.dll`;
no proprietary shader bytes or DLL are packaged in these source files.

Validation completed on 24 October 2026:

- `test_cadence.c` compiles the production helper with `-Wall -Wextra -Werror`.
  x2/x3/x4 at 60/120/144 Hz, redraw stability, and pair reuse/seek/drop history
  actions pass.
- The isolated candidate executable compiled with LuaJIT, JavaScript,
  VapourSynth, D3D11/Vulkan, and full LSFG shader conversion dependencies.
- `verify_runtime.py` ran a local 512x288 ten-bit SDR fixture for three seconds,
  using actual `gpu-next`/D3D11 and RGBA16F quality/full-flow LSFG x3.
  A later direct stationary pixel check recorded 210 interpolated, 140 real,
  4 startup fallback refresh draws, 354 total; reported frame-drop-count was zero. Input/output params remained
  ten-bit at the exact 512x288 raster. Proof is in
  `.private/lsfg-gpu-proof/{runtime.json,summary.json,runtime.log}`.

The short runtime check establishes real GPU execution and source-raster/format
retention. It is not a full-episode, combined-upscaler throughput, HDR, or
motion-artifact/brightness comparison. Cold shader compilation took roughly
2.9 seconds before the first generated result; no instant cold-start promise
is made. GPU-resident LSFG still consumes GPU compute and video memory.

Official API references:

- https://github.com/ArcheyChen/mpv-lsfg-vk
- https://github.com/mpv-player/mpv/blob/master/include/mpv/render.h
- https://github.com/haasn/libplacebo/blob/master/src/include/libplacebo/utils/frame_queue.h
- https://github.com/haasn/libplacebo/blob/master/src/include/libplacebo/colorspace.h

Build/package via `tools/build-mpv-gpu.ps1` and the dependency helper. Keep the
candidate isolated until the exact user PlayKit scripts/config and combined
upscale recipe have been validated; do not claim this source directory or its
unit checks alone mean the installed desktop player has switched backends.

Combined General 4K check (same day, later candidate):

- Exact installed `ESRGAN_Light_RealESRGANv2_animevideo_xsx2.vpy` and
  `Anime4K/Anime4K_AIO_optQ.glsl` processed a local 1920x1080 ten-bit fixture
  to 3840x2160. LSFG x2 kept that raster, quality mode and flow=1.0.
- A corrected four-second warm comparison without display-FPS overrides
  measured 21.12 source fps from media-clock progress for General alone and
  21.31 with native LSFG. No frame/decoder-drop deltas were reported; native
  refresh-draw deltas were 172 generated, 258 real and zero fallback. This
  sample shows no additional measured slowdown, not guaranteed full23.976fps:
  both runs' media clock progressed below source-rate realtime in this setup.
- A test-only diagnostic read actual real/generated GPU textures through
  separate tiny readable staging textures after three media seconds. Four
  pairs of black/gray/white patches were finite and correctly nonblack where
  expected; maximum original/generated patch-mean difference was0.00009155.
  The direct no-VS white control also held generated phases within one
  half-float code of original white. These checks do not prove artifact-free
  interpolation for all moving scenes.
- Probes are opt-in using `JUB_LSFG_PROBE_FRAMES` (maximum12) and optional
  `JUB_LSFG_PROBE_START`. Normal rendering textures remain GPU-only and perform
  no readbacks. Screenshot commands re-render the source and cannot verify
  actual LSFG-generated textures.
- Test-only SDR target settings isolated color validation. No Windows display
  setting was changed. Earlier forced120Hz and direct-texture diagnostic reads
  produced misleading results; they are superseded by the corrected proof.
- Corrected fallback counters count only actual LSFG textures as generated;
  fallback normal renders are no longer mislabeled by queue interpolation PTS.
- Proof: `.private/lsfg-gpu-combined/{summary.json,verified.json,pixels.json}`;
  recheck existing capture using `check_combined_pixels.py` without GPU work.
  Cold first-video times were2.14s baseline and4.44s combined with shader/model
  initialization; warm steady figures exclude that initialization.


SDR work RGB on HDR desktop targets (later same-day delivery):

The renderer now splits output color management for SDR sources when the final
window target is HDR. It preserves the source's SDR gamut and transfer in the
RGBA16F work images, so wide-gamut SDR is not clipped to Rec.709 merely to run
LSFG. Input ICC/LUT, artistic adjustments, debanding and selected video shaders
run once before interpolation. Display ICC, global output LUT, final HDR mapping
and dithering run once after interpolation to the unchanged real target.
The special global CONVERSION-LUT rule that overrides input ICC is retained.
SDR target rendering retains its direct path. The final resize now uses the
configured scaler/downscaler; subtitles/OSD are no longer composed twice.

A controlled PQ/BT.2020 test on the real HDR swapchain used the exact General4K
recipe and LSFGx2. The log confirms SDR work transfer1 (BT.1886) and actual target
transfer12 (PQ), with 3840x2160 RGBA16F, flow1.0 and quality mode. Four-second
warm samples measured20.98 source fps from clock progress for General alone and
22.90 with LSFG, with zero frame/decoder-drop deltas. Native draw deltas were
185 generated,277 real and zero fallback. No extra measured slowdown appeared
in this short sample; both results remain below guaranteed23.976fps realtime.

Twenty-four delayed interior patch samples from four original/generated source
pairs were finite with the expected black,gray,white levels; maximum patch-mean
difference was0.00009155. This verifies actual LSFG work texture contents and
native execution on a managed HDR output path, not a full moving-scene visual
comparison. Proof: `.private/lsfg-gpu-combined-hdr/{summary.json,verified.json}`.

The HDR desktop support does not claim actual HDR source interpolation.
PQ/HLG source video remains a clearly reported unsupported case, and output-stage
custom shaders that depend on cross-stage saved textures cannot safely be split
and are reported explicitly. No Windows HDR setting is modified.

Desktop redraw/pacing repair and remaining limit:

- OSD/statistics redraws no longer invalidate processed video or reset the
  temporal model. Real shader/scaler/color/EQ changes explicitly invalidate the
  video cache. Subtitles/OSD continue to update independently.
- A negative ideal-vsync offset now selects the preceding retained source pair
  from media PTS rather than displaying the next original frame too early.
  Unit checks cover x2/x3/x4 at60/120/144/165Hz and that boundary.
- A partial libplacebo queue report no longer discards a valid pair's generated
  texture/history. The regression check caught two computations per unique
  generated image; after the repair computed and unique counts match1:1.
- `lsfg-stats` adds unique_original,unique_generated,repeated,generated_computed,
  source_renders,video_invalidations,width,height. Unique counters describe
  images selected by the renderer before flip, not hardware scanout frequency.
- The optional LSFG menu Status panel displays unique renderer rates, current
  mode/quality/flow/raster and recent two-second drop/mistimed/delayed deltas.
  Selecting a mode never opens that panel or builtin full Stats. Full Stats
  remains user-controlled through I. Reset recent statistics starts a fresh
  panel window without rewriting the player's lifetime counters.
- Native selections on a stock/updater-replaced MPV now fail clearly rather
  than silently falling back to CPU-staged VapourSynth. Legacy staging requires
  the explicit jub-lsfg-compatibility script message. Unchanged VF/VO values
  are not rewritten during native mode selection, avoiding unnecessary model
  and video-output reinitialization.

The final focused proof targets the user's actual DISPLAY2 at its natural
165Hz, confirmed through display-names and display-fps, with no display override.
A local1080p ten-bit source used nativeLSFGx2/fullflow/quality plus frequent OSD
updates. Over4.094s,68source and68generated unique images were selected; exactly
68phases were computed,68sources rendered, and there were zero video-cache
invalidations,fallbacks,drops,decoder drops or mistimed increments. However,
51new delayed-render events occurred; measured presentation feedback was113.91Hz
and jitter0.549. The following nativeOFF stage advanced at approximately24fps
with zero new delayed events; mistimed counters are unavailable in audio-sync
and observed-refresh feedback is stale there. The capture crosses a fixture
loop; delayed/drop totals are aggregated across counter resets.

Therefore the cache/recomputation defects are repaired, while the user's
remaining165Hz presentation/deadline problem is NOT established as fixed.
Do not describe these backend counters as visible scanout FPS or claim that
native LSFG now has zero cost. Further work needs focused presentation/GPU
scheduling investigation rather than reduced resolution/flow/model precision.
No additional broad benchmark suite was run.
Proof: `.private/lsfg-pacing-display2/{runtime.json,proof.json,runtime.log}`.
Reanalyze existing capture without playing media:
`python pc/native/lsfg-gpu/verify_pacing.py --read-capture`.
