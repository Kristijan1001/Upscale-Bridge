# Local GPU frame generation

**LSFG 4** (since HyperMPV v2.5 and Upscale Bridge v1.0.34): HyperMPV offers it next
to LSFG 3.1 under **Frame Interpolation > LSFG version**, the Bridge as **LSFG 4
x2 / x3 / x4** under Motion smoothing. It needs Lossless Scaling 3.3 or newer. The
desktop player runs the original shaders directly on Direct3D 11; its frames match
Lossless Scaling's own output pixel for pixel. The tablet's own frame generation
stays on 3.1. The notes below describe the 3.1 integration it builds on.

The normal PlayKit `mpv.exe` now contains the GPU renderer integration. Open a
video normally and choose **Frame Interpolation > LSFG 3.1 > x1/x2/x3/x4**.
There is no separate LSFG player launcher. This is a custom MPV build: replacing
`mpv.exe` with an upstream/stock update removes native LSFG. The existing
config, scripts and upscalers are retained, but this renderer integration must
be rebuilt against a new MPV version. A stock executable reports the missing
native backend; it does not silently switch to the slower compatibility path.

The LSFG submenu includes **Status** and **Reset recent statistics**. Status
shows unique source/generated output rates, processing raster, sync mode and
recent drop/late deltas. Repeated refresh draws are not counted as new generated
frames. Builtin MPV Stats is still available through its usual controls.

x1 disables generation; the existing
upscaling filters remain. x2-x4 run after the selected VapourSynth and GLSL
picture processing and before subtitle/OSD composition.

Frames remain in GPU textures through desktop LSFG. The menu selects quality
mode, full optical-flow scale and the full processed video raster. It disables
the separate built-in temporal blender while active and restores presentation
options on Off. The original MPV worker is retained under `bridge-engine/`;
`pc/bridge-config.json` pins Bridge exports there, so desktop replacement does
not also change the Bridge's established video pipeline.

The owner's installed `Lossless.dll` is read at runtime. No proprietary DLL or
shader asset is included in the player package or Android APK. Desktop build
and deployment helpers, full source and licenses are retained in this project.
Normal PlayKit config, scripts, Python, ONNX profiles and existing libffi are
preserved. The new dynamically linked build lacks the optional subrandr
SRV3/WebVTT renderer; ASS/SRT and ordinary FFmpeg subtitle support remain.

Desktop validation: actual generated texture patches and exact General
1080p-to-3840x2160 + Anime4K AIO + LSFG x2 passed on SDR and PQ HDR targets.
Four-second warm comparisons showed no additional measured slowdown and zero
dropped-frame deltas. They do not guarantee real time for every 4K/8K recipe.
See `pc/native/lsfg-gpu/README.md` and `.private/lsfg-gpu-combined*/` for values.
The real normal-MPV menu was exercised after repairing the VO setter; it
reported generated frames without the unsupported-property-format error.
Actual HDR sources and target-dependent OUTPUT hooks remain unsupported for
LSFG; ordinary MPV rendering remains available.

## Desktop timing repair - 25 October 2026

Native LSFG now retains video/history on OSD-only redraws, keeps valid pairs
when a partial render queue still contains them, and reuses the selected
native image for paused/OSD redraws. A genuine fallback clears that retained
image. Changing real processing/color options or seeking invalidates it.

The native stage's repeat clock now consumes actual elapsed presentation time.
It retains bounded refresh debt across ordinary source boundaries, accounts
for existing A/V correction, and resets on seeks/pauses/discontinuities. Repeat
consumption stays private until presentation completes, avoiding a race with
the core's next-frame queue. Normal LSFG-Off scheduling is unchanged. The
automatic audio-sync profile is gated while native LSFG is selected.

On the 165 Hz DISPLAY2 short full-quality 1080p x2 check with 20 Hz OSD changes,
the previous clock produced 33.2 unique renderer images/sec. The repaired
clock/OSD path produced 47.76 without audio and 47.43 with actual muted WASAPI.
The latter advanced 24.08 source fps, generated 23.84 unique frames/sec, had
zero new source/decoder drops, mistimes, fallback or video invalidations, and
maximum sampled A/V difference 15.437 ms. Unique images are selections before
flip, not a hardware scanout measurement. Raw delayed-refresh/jitter counters
remain nonzero; perfect physical refresh pacing and artifact-free long-episode
playback are not established. No flow/raster/precision reduction or forced
monitor-Hz setting was used. Final safety hardening also invalidates the cached
native redraw image when an actual fallback replaces it; the final binary was
rebuilt and all deployed hashes verified.

The normal MPV exe SHA256 is
`f318239aad17799ec89e3e102bc00d20185f5039e2aa8af50345a8b4dcb78647`.
Evidence: `.private/desktop-lsfg-final-delivery.json` and the saved
`.private/lsfg-clock-display2-d3d11-{silent,wasapi}/` captures.

## Match display mode and refresh-clock fix - 25 October 2026

**Frame Interpolation > LSFG 3.1 > Match display** (`lsfg-multiplier=display`)
generates one image per display refresh, at that refresh's exact media position
(LSFG's timestamp input is continuous). Fixed x2/x3/x4 snap to a 1/N grid, so
unless the refresh rate is an exact multiple of the source rate each image stays
up for an uneven number of refreshes: x2 on 120 Hz is a 2-3-2-3 hold pattern,
on 165 Hz 3-4, on a 66 Hz Remote Desktop screen 1-2. That uneven hold pattern
was the reported "jitter". Cost: one LSFG generation per refresh minus the
source frames (about 96/s at 120 Hz, 141/s at 165 Hz for 24 fps video), so very
heavy 4K recipes on 165 Hz may need x2-x4 instead.

The elapsed refresh clock (`lsfg_elapsed_clock.h`) started its credit exactly on
a refresh boundary after every re-sync, so a present 1% early counted as zero
refreshes (repeated image) and the next as two (skipped image). Credit now starts
half a refresh in, i.e. rounds to the nearest refresh. This affects all modes.

Real-GPU check, `pc/native/lsfg-gpu/verify_match_display.py`, physical 120 Hz
DISPLAY1, 1080p motion fixture: x2 selected 48.0 unique images/s over 115.3
draws/s; Match display selected 115.6 unique images/s over 115.6 draws/s, one
LSFG computation per unique image, zero fallbacks/drops. Before the clock fix the
same check on the 66 Hz RDP screen reached only 53 unique of 66. Unit checks:
`test_cadence.c` (display-matched 59.94/66/120/144/165 Hz) and the new +-3%
present-jitter case in `test_elapsed_clock.c`, which fails on the old header.
Deployed `mpv.exe` SHA256
`b368fa729c3602960cf0a2e1b0fef7c50db8b953f5f79eecd7895550af7e94d1`; previous exe,
menus and sources are in `.private/match-display-before-20261025-130922/`.

Do not judge pacing through Microsoft Remote Desktop: its virtual monitor (66 Hz
here) has no real vsync and RDP re-encodes the desktop at its own rate.

**Root cause of the remaining desktop stutter (all modes, LSFG off too):** the
NVIDIA driver profile for `mpv.exe` forces **Vertical sync = Force Off**
(0x08416747), while the global profile caps Max Frame Rate at 116 with G-SYNC
Compatible and Low Latency On. Unsynced mpv held near 116 by the cap measured
113-114 observed Hz, jitter ~0.5 and ~9 delayed frames/s on the 120 Hz TV
(`measure_real_playback.py`, Cyberpunk ep 1, `.private/lsfg-real-playback/baseline`).
With the cap removed for mpv it presented 4,000-6,000 frames/s
(`after-cap-off`). display-resample requires vsync. Needed mpv.exe profile:
Vertical sync = Use the 3D application setting (or On), Max Frame Rate = Off,
Monitor Technology = Fixed Refresh, Low Latency Mode = Off. Read-only NvAPI DRS
check script: setting IDs 0x00A879CF (vsync), 0x10835002 (FRL), 0x007BA09E.

Owner applied that mpv.exe profile; verified via NvAPI (vsync = Use 3D app
setting, FRL 0). Same Cyberpunk measurement (`after-vsync-fix`), 120 Hz TV,
6 s windows: LSFG off 120.00 Hz observed, jitter 0.004, 0 delayed/mistimed;
LSFG On (per refresh) 120.00 Hz, jitter 0.005, 0 delayed, 120.0 unique
images/s over 120.0 draws/s (exactly 5 per source frame); fixed x2 0 delayed,
48 unique/s (its 0.23 jitter figure follows the LSFG cold-start spike).

General 1080p (ESRGANv2 x2 VS + Anime4K AIO Q -> 3840x2160 LSFG raster), same
episode, warm 8 s windows (`general-1080p-warm`): LSFG off 0 delayed, jitter
0.011; x2 0 delayed, jitter 0.004, 48 unique/s; On (per refresh) 1-2 delayed per
window, jitter 0.044-0.070, ~119 unique/s; media speed 1.00 in all. The per-refresh
4K LSFG load on top of ESRGAN is at the edge: an occasional missed refresh.

Automatic native-resolution flow (menu script, no rebuild): `lsfg-flow-scale` =
max(decoder w/h ÷ processed w/h), clamped 0.25-1.0, recomputed when
`video-out-params` changes while LSFG is on. Unscaled video keeps 1.0; General
1080p->4K gets 0.50 (motion at 1920x1080, generation still warps the full 4K
frame). Re-measured (`general-1080p-native-flow`), three warm 8 s On windows:
0/0/0 delayed (before: 1-2 per window), jitter 0.012/0.074/0.009, unique
119.2/117.4/120.0 per 120 draws/s, media speed 1.00. The middle window still
repeated ~2.6 images/s during a jitter spike without a counted missed refresh.

Native 4K source, no upscaler (Aki Sora 01, 3840x2160 HEVC 10-bit SDR,
`native-4k`): auto flow stays 1.0. LSFG On, three warm 8 s windows: 0 delayed,
jitter 0.004/0.004/0.004, 120.0 unique per 120.0 draws/s, media speed 1.00; the
first includes the one-time LSFG compile spike and still missed nothing. x2: 0
delayed, 48 unique/s. Full-flow per-refresh 4K LSFG alone fits the 5080; the
General misses came from sharing the GPU with ESRGAN.

Remaining General repeats, root cause and fix: a per-refresh trace
(`JUB_LSFG_TRACE=<csv>`, opt-in in `vo.c`) showed reported present spacing
alternating 0.86/1.14 refreshes under ESRGAN load while every pair summed to 2.0
(no real miss). The elapsed clock's leftover drifted (interval estimate slightly
off) until it sat beside a boundary, then the wobble produced used=0/2 pairs:
57 repeated + skipped images in 28 s. The clock now pulls the leftover 25% back
toward half a refresh on refresh-aligned steps (|steps - round| < 0.35); genuinely
unaligned presents (vsync off + cap) keep full carry. New unit case (+-14% wobble,
0.3% drift) fails on the previous header. After: 30 s uninterrupted General 4K
On, 0 repeated images, all 3361 steps used exactly 1 quantum, 0 delayed,
119.999 Hz observed, 120.0 unique per 120.0 draws/s; native 4K unchanged (120/120,
0 delayed). The reported jitter stays ~0.066 under ESRGAN: that is the timestamp
wobble itself, not display timing. Re-selecting the active LSFG mode is now a
no-op (it used to cycle lsfg-enable and cause a 2-3 refresh hitch).
An mpv.exe outside the PlayKit folder does not get the owner's NVIDIA mpv.exe
profile and falls back to the global 116 cap/G-SYNC (measured 108 Hz, 83 delayed).

**Even x2/x3/x4 (supersedes the fixed grid and the display default below).**
`lsfg-multiplier=N` now generates at the lowest rate >= N x source that divides
the refresh rate (`mp_lsfg_even_divisor`), holding every image exactly k
refreshes (`mp_lsfg_hold_time`) at continuous LSFG timestamps. 24 fps: on
120 Hz x2 = 60 fps, x3/x4 = 120; on 144 Hz x2 = 48 (exact), x3 = 72, x4 = 144;
on 165 Hz x2 = 55, x3 = 82.5; a 48 Hz TV mode gives exact x2. `display` = every
refresh. Default is 2. The old fixed 1/N grid (`mp_lsfg_phase`) is removed.
Switching multipliers no longer recompiles the LSFG graph. The VO queue keeps a
2-frame radius under LSFG so a hold that straddles a source boundary reuses its
image (before: x2 showed 69 unique/s instead of 60 on 120 Hz).
Menu: Frame Interpolation > LSFG x2 / x3 / x4 / every refresh (max) / Off /
Status, flat. Measured Cyberpunk 120 Hz: x2 59.94 unique/s, x3/x4/every
refresh 120.0, all 0 delayed. Jellyfin MPV Shim launches this same PlayKit
mpv.exe with the owner's config (`mpv_ext_no_ovr`) plus `--hwdec=no --osc=no`
and its mouse.lua; `measure_real_playback.py --shim` reproduces that launch:
x2 60.0, x3 120.0, every refresh 120.0, 0 delayed, no script errors.

Owner also wanted exact video-rate multipliers: `lsfg-multiplier=exact2/3/4`
(stored -N, `mp_lsfg_exact_phase`) generate exactly N x the video FPS at j/N
phases, uneven on screens that are not a multiple (x2 on 120 Hz holds 3,2).
Menu (flat): LSFG x2/x3/x4 smooth, LSFG x2/x3/x4 video FPS, LSFG every
refresh (max), LSFG Off, LSFG Status. Shim-style measurement, Cyberpunk 120 Hz:
x2 smooth 59.94, exact2 48.05, exact3 72.0, exact4 96.0 unique/s, all 0 delayed.

Since 25 October `lsfg-multiplier` defaults to `display`; the menu shows
**LSFG 3.1 > On - smooth** and keeps x2-x4 under **Fixed multiplier**. The LSFG
Status panel is top-right so builtin Stats (I) does not overlap it.

## Bridge portable-runtime repair - 25 October 2026

The preserved `bridge-engine/mpv.exe` needs the main PlayKit directory in its
child-process PATH to locate portable VSScript/Python dependencies. Setting cwd
alone reproduced error 0x7e. `pc/worker.py` now adds that directory only to the
MPV child's environment. The original worker exe and system PATH are unchanged.
The live tray engine was restarted. A production General-preset export completed
at 3840 x 2160, HEVC 10-bit, 3 frames; the original error reproduces without the PATH
entry and disappears with it. No Android update is needed for this repair.
Evidence: `.private/bridge-vsscript-loader/general-export.json`.

## PC-assisted tablet frame generation - 11 November 2026 (chosen route)

The owner chose PC-assisted generation for the tablet. The PC generates the
frames and streams the higher-rate video; the tablet only decodes it. On the
tablet: add **LSFG 3.1 x2 / x3 / x4** (Motion smoothing) to the add-on chain
next to an upscaler such as General, High quality. Exact-RGB keeps the older
VapourSynth stage.

High quality pipeline: MPV/VS upscalers -> FFmpeg libplacebo GLSL ->
`pc/native/jub_lsfg_pipe.exe` -> NVENC. Generating after the shaders matters:
the old VS position ran Anime4K on every generated frame too, which the GPU
could not afford. Originals pass through byte-exact; generated frames match
the VS adapter at 53-57 dB luma PSNR (conversion rounding only). Flow is
estimated at the source resolution (General 1080p -> 0.5). Audio/video extents
match (25.003 s video vs 25.024 s audio), subtitles via the packet mux work, and
startup (first frame ~3.5 s) is unchanged.

Speed on the RTX 5080 (`.private/lsfg-bridge-probe/results-20261111.json`,
realtime factor = encoded fps / delivered fps):

| Combination | Before | Now |
|---|---|---|
| General + LSFG x2 (4K, 47.95 fps) | 0.50 | 0.90-1.06 (GPU ~98%) |
| General + LSFG x3 (71.93 fps) | - | 0.90 |
| ESRGAN x2 + LSFG x2 | 0.57 | 1.17 |
| Native 4K + LSFG x2 | 1.03 | 1.28 |

General + LSFG x2 is at the GPU's limit: ESRGAN + Anime4K alone use ~77% of
the GPU at 24 fps, and other apps (Firefox) took ~10% during the runs. Expect
occasional buffering on heavy scenes or with other GPU load; x3/x4 with
General is not real time. No flow, raster or precision was reduced.

Also fixed in the shared VS adapter (`jub_lsfg.py`, host ABI 2): VS runs
ModifyFrame callbacks one at a time and parallel requests finish out of order,
so pairs were processed out of order and the optical-flow history was reset
(non-deterministic output, extra warm-ups). Pairs are now processed strictly in
order (bit-identical to a one-request run at 1/4/16 requests, x2/x3/x4), and the
host no longer re-uploads the previous frame and stages rows in parallel: 4K x2
47 -> 100 fps.

Not verified: playback on the tablet itself. The new streams use the existing
decode path (48/72/96 fps HEVC Main10 at the processed raster). A 120 Hz
panel shows 48 fps with an uneven 2-3 refresh cadence; x5 (120 fps) is not
offered.

## Tablet stage

The optional Android stage is in **Video settings > Tablet frame generation**
and the player's **Picture & sound** menu. It is Off by default. A selection is
saved for the next video, preserving the active Jellyfin session. The app
retrieves the owner's DLL once from its paired PC using authenticated,
bounded, SHA256-verified transfer, then caches it in private app storage.

The implementation uses MPV's render API into RGBA16F hardware buffers, native
Vulkan LSFG on the tablet, and an EGL ten-bit presenter. It requires Android10+
and the relevant Vulkan/EGL features. It does not use screen capture, an
accessibility overlay or a software video decoder. When local generation is
enabled it uses hardware-copy interop; the normal Bridge decoder remains the
established ten-bit `mediacodec-copy` path. The encoded stream and PC recipe
retain their full resolution. The local stage operates on the player's
existing display canvas, like any final display rendering stage.

The native Mali probe passed using the actual owner-DLL loader, FP32 quality,
full flow and RGBA16F. In-player validation is recorded separately; shader
execution alone is not evidence of smooth full-screen frame generation.
Real/generated/presented/skipped counts and native errors are exposed in the
local-stage menu. No resolution/flow/precision reduction is used to hide a
missed processing budget.
The installed-player test of the full-quality tablet stage reached 171-179 ms
per source pair at a 2960x1848 presentation surface. A 23.976 fps source allows
about 41.7 ms per pair; no generated frames reached their deadlines in that
sample. Native shader execution is proven, but usable full-screen tablet LSFG
is not. It stays Off by default. No lower raster, flow scale or precision was
silently selected. This optional stage's measured-budget safeguard suspends
neural generation after warmup when its median pair cost exceeds the actual
source-frame budget, retaining ordinary original-frame presentation and a
clear warning. The final safeguard is build/unit verified; its post-suspension
playback rate has not been checked on the locked tablet. The previous clock
unit fix was verified in the installed player. The temporary test helper was
removed; tablet power/lock and debugging settings were not changed.

Android9031 update: the actual offscreen decoder/render/LSFG/presenter path now
passes a640x384 timing proof, including244 generated images actually consumed,
P010 hardware decode and exact restoration of a deliberately nonzero audio
baseline. This validates scheduling and lifecycle at the test raster, not
full-resolution realtime or visible playback. Full-resolution moving-pattern
GPU cost remains166.56ms/pair. No user quality settings were reduced. A private
full-precision tiled-kernel prototype is under investigation; the realtime
processing-route question remains pending.
