# Upscale Bridge Android

This is a local fork of **mpv-android**, application ID `io.github.kristijan1001.upscalebridge`. It retains upstream Kotlin controls, JNI, libmpv, libass subtitles, fonts, audio/subtitle menus, gestures, PiP, media session and settings. The source namespace `is.xyz.mpv` is retained for JNI compatibility. It installs separately from official mpv Android.

Upstream source: <https://github.com/mpv-android/mpv-android>, snapshot `62013d44a6d30c26649a07c703c7626e9dd2ea99`. Native libraries came from <https://github.com/mpv-android/mpv-android/releases/download/2026-09-17/app-default-arm64-v8a-release.apk>, preserved in `vendor/`, with the local P010 decoder patch described below.

`LICENSE` and upstream author notices are preserved. Native components retain their licenses; upstream release/buildscript sources and the local FFmpeg patch remain available with this project.

## Delivery and build


Run `build-release.ps1` to build and prepare the delivery. It uses `build-candidate.ps1` for release compilation, release lint, signing, 16KB ZIP alignment, every native ELF LOAD alignment, package identity and native/shader source checks. It then copies the identical verified APK to the delivery name and writes BUILDINFO.json. Both scripts accept local SDK/JDK/Python paths. The stack is Android SDK36, Gradle9.4.1, AGP9.2.1, JDK17 and NDK28.2.13676358.

`build-candidate.ps1 -VerifyOnly` repeats candidate checks without rebuilding. `verify-candidate.py --apk "Upscale Bridge.apk" --report BUILDINFO.json` checks the delivered file. Nothing is installed automatically or published.

Preserve `.private/`: it holds the signing key needed for in-place updates and the original native decoder backup. The builder temporarily selects `native-ffmpeg/full-libs/libavcodec.so`, then restores the source library present before the build. The current source library already contains the device-proven patch; `.private/official-native/` preserves the original. Native source, patch, build instructions and ABI checks are in `native-ffmpeg/`.

## Jellyfin and controls

The tablet interface uses a cinema-style playback dock, a thin seek line with drag preview, accessible transport controls, animated loading feedback, and scrollable audio/subtitle sheets. Picture Studio combines a searchable catalog with an ordered processing chain. Each chain entry has independent on/off, reorder, and Remove controls. Changes stay in the draft until Apply; closing the editor leaves saved settings intact. Pairing details stay collapsed after connection, and external Jellyfin playback opens directly into the player handoff. Motion follows Android's animation setting.

Choose External player and System default in Jellyfin Android, then choose Upscale Bridge. Its authenticated URL, title, resume position and external subtitle URLs become a request to the paired PC engine. The source request is retained for profile replacement; the seek bar, gestures, media session and ten-second controls operate in original episode time.

Pair once with the LAN address and temporary code shown by Start Bridge.cmd. Tokens stay in private preferences, and Android backup is disabled. The default is **GENERAL 1080p ESRGANv2 x2 + Anime4K AIO / High quality** (`general-hq`), imported from the exact installed menu entry. The tablet picker groups recipes into searchable cards with categories, current selection and unavailable reasons. A quality selector offers High quality and Exact RGB for each recipe. Existing installations migrate once to High quality while preserving their selected recipe; an explicit Exact RGB choice is retained afterward. The catalog refreshes before each new Jellyfin session.

9012 adds an ordered multi-selection editor. Each installed menu entry can be enabled alongside others, switched off without losing its order, or moved up/down. Apply sends the complete immutable enabled chain at the current source position. Turn all off persists an empty enabled array. `addon_selection` stores ordered `{id,enabled}` preferences; `profileIds` and `quality` carry the enabled snapshot to the PC. General remains a combined entry; matching stages shared by several entries run once.


The player returns final absolute position and duration to Jellyfin using the upstream mpv external-player result contract. It posts actual playback progress to the PC every ten seconds and deletes the session on exit. Outside PiP, a player left in the background closes after two minutes; PC expiry also handles abrupt client loss.

## Stream and subtitle contract

Public `GET /api/health` and `POST /api/pair` establish the connection. Bearer-authorized endpoints cover profiles and session creation, seek, pause, progress and deletion. Stream addresses are absolute and tablet-reachable. `startSeconds` maps output-relative video/audio timestamps to episode time; `durationSeconds` describes the original item.

Subtitle-only MKV bundles preserve the complete original subtitle timeline, all tracks and font attachments. `subtitleTimeBase="source"` and `subtitleDelaySeconds=-startSeconds` map them to the output clock without clipping active PGS cues or restarting ASS animation. `subtitleState` reports preparing/ready/none/error; `subtitleUrls` stays empty until the bundle is ready. Video starts immediately. Ready bundles attach once on a background executor, guarded by session, generation and stream address; already-ready bundles can load as per-file options. Audio/primary/secondary subtitle choices and delay adjustments survive replacement.

Jellyfin's external intent supplies external subtitle choices but not embedded audio/subtitle preselection. Embedded tracks remain selectable through mpv's native track menus. Explicit subtitle index `-1` keeps them off while retaining the available tracks.

## Quality modes and hardware decoding

Accepted hardware HEVC transports:

- `hevc-main10-high-quality-yuv420`: ordinary logical-size 10-bit HEVC, NVENC CQ16 VBR with a default 100 Mbps video ceiling. This lossy mode needs no reconstruction shader and is the default for smooth playback.
- `hevc-main10-lossless-rgb-planes-v2`: logical `W × H` RGB10 becomes `2W × H`, with Y=`R | G`, U=B upper half and V=B lower half. SAR1:2 preserves picture geometry. No RGB-to-YUV conversion or chroma resampling occurs.
- `hevc-main10-lossless-rgb-atlas-v1`: the earlier `2W × 2H` layout stores RGB in luma quadrants with neutral chroma. It remains available for earlier sessions/diagnostics.

Bridge playback forces `gpu-next`; Exact RGB supplies its matching reconstruction shader with each loadfile. High quality supplies no packed-RGB shader or carrier subtitle-aspect override. Decoding requires hardware `mediacodec-copy`, HEVC and original ten-bit planes; `hwdec-software-fallback=no` prevents software fallback. Decoder switching is disabled during Bridge playback. An eight-bit or unexpected decoder result is rejected. Ordinary local mpv playback keeps upstream settings.

The patched FFmpeg MediaCodec path requests P010 and correctly copies sixteen-bit samples, crop and stride. Copy mode still decodes in hardware; it exposes planes for reconstruction instead of converting them through an Android external RGB texture. V2 sets `sub-ass-video-aspect-override=1` so libass does not squeeze subtitles by the carrier's pixel aspect.

The reference is clipped/quantized post-processing RGB10. Host GPU reconstruction and device hardware sample readback are exact. Earlier physical playback showed reconstructed color and subtitles over LAN, and the new picker/search were inspected on-device. Native5920×1664 hardware decode measured27.954fps; synthetic General PC processing measured26.82fps after warmup,6.04% average NVENC utilization and approximately258Mbps. Those measurements do not establish every recipe's throughput.


## Main changed sources

- `BridgeApi.kt`: pairing, quality preferences/migration and HTTP requests.
- `bridge/BridgeActivity.kt`: connection dashboard and Jellyfin entry point.
- `BridgeProfiles.kt`: tablet preset cards, categories/search and selection.
- `BridgeSession.kt`: episode clock, seek/profile/pause/progress and lifecycle.
- `BridgeTransport.kt` and the two `assets/bridge-rgb-*.glsl` files: hardware requirements and exact reconstruction.
- Hooks in `MPVActivity.kt`, `MPVView.kt`, `BaseMPVView.kt` and `Utils.kt` retain upstream playback while routing Bridge controls.

Existing Jellyfin, Windows PlayKit, Shim and other Android installations are not replaced.
