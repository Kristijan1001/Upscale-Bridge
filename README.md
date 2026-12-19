<p align="center">
  <img src="assets/upscale-bridge-banner.png" alt="Upscale Bridge" width="100%">
</p>

<p align="center">
  <a href="https://github.com/Kristijan1001/HyperMPV/releases/latest"><img src="https://img.shields.io/github/v/release/Kristijan1001/HyperMPV?label=HyperMPV&style=for-the-badge&color=d946ef" alt="HyperMPV download"></a>
  <a href="https://github.com/Kristijan1001/Upscale-Bridge/releases/latest"><img src="https://img.shields.io/github/v/release/Kristijan1001/Upscale-Bridge?label=Upscale%20Bridge%20PC&style=for-the-badge&color=38bdf8" alt="Upscale Bridge PC download"></a>
  <a href="https://github.com/Kristijan1001/Upscale-Bridge/releases/latest"><img src="https://img.shields.io/badge/Android%20app-APK-9af4dc?style=for-the-badge&labelColor=0c1728" alt="Upscale Bridge Android app"></a>
</p>

<p align="center">
  <a href="https://github.com/Kristijan1001/HyperMPV"><b>HyperMPV</b></a> — the player &nbsp;·&nbsp;
  <a href="https://github.com/Kristijan1001/Upscale-Bridge"><b>Upscale Bridge</b></a> — streams HyperMPV's upscaling to your tablet &nbsp;·&nbsp;
  <a href="https://github.com/Kristijan1001/Upscale-Bridge/releases/latest"><b>Android app</b></a>
</p>

<a href="https://buymeacoffee.com/kristijan1001" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" width="160" alt="Buy Me a Coffee"></a>

# Upscale Bridge

**Watch your PC's AI-upscaled, frame-generated video on your Android tablet.**

Your PC does the heavy lifting — neural upscaling (ESRGAN / AnimeJaNai / CUGAN on TensorRT), Anime4K shaders, RIFE or LSFG frame generation — then encodes the result with NVENC and streams it to the tablet over your Wi-Fi. The tablet just decodes and plays. Same picture as your desktop, from the couch, the bed or the toilet.

It uses the presets from **[HyperMPV](https://github.com/Kristijan1001/HyperMPV)**, my supercharged mpv build — anything that player can render, the tablet can watch.

---

## Highlights

| | |
|---|---|
| 📺 **Jellyfin external player** | In Jellyfin for Android pick *External player → Upscale Bridge*. The episode, its audio/subtitle tracks and your position go to the PC; the processed picture comes back. |
| ➡️ **Continue on tablet** | Watching something in HyperMPV on the PC? Tap one button on the tablet and it continues there — local files, Jellyfin, TorBox / Real-Debrid streams, and the **whole playlist**. When you close the tablet player, the PC switches to the episode and time you stopped at. |
| 📂 **Play anything from the tablet** | Pick a file, use *Open with* or *Share* from any app — any video file or link — and the PC upscales it for you. |
| 🧠 **Every HyperMPV preset** | Build a chain in the player: upscaler + shaders + frame generation, reorder, toggle, apply. Changes restart processing at your current position. |
| 🎞️ **Frame generation** | RIFE x2/x3, or **LSFG 4 and LSFG 3.1, x2 / x3 / x4** (Lossless Scaling) generated after every upscaler and shader. |
| ⏩ **Instant skips** | Double-tap ±10 s. If the target is already buffered on the tablet, it jumps there instantly and keeps the buffer. |
| 🔁 **Self-healing** | Survives seeks, Wi-Fi hiccups and even a PC engine restart — the tablet reconnects and resumes at the same position. |
| 🎚️ **Two quality modes** | **High quality** — 10-bit HEVC (NVENC P3, CQ 16). **Exact RGB** — a lossless RGB10 carrier, bit-exact to the processed frame. |
| 💤 **Pause-aware buffering** | The PC renders a rolling reserve ahead of playback (30 s by default) and keeps filling it while you're paused. |

## Screenshots

<p align="center">
  <img src="assets/screenshots/tablet-player.jpg" alt="The tablet player with the PC-processed stream">
</p>
<p align="center"><sub>The tablet player: the picture is rendered on the PC through the processing chain (here <i>General +1</i>), streamed back and decoded in hardware. ±10 s, audio and subtitle tracks, stats, playlist and loop are one tap away.</sub></p>

<table>
  <tr>
    <td width="50%"><img src="assets/screenshots/tablet-continue.png" alt="Continue on tablet card"></td>
    <td width="50%"><img src="assets/screenshots/tablet-home.png" alt="Tablet home screen"></td>
  </tr>
  <tr>
    <td><sub><b>Continue on tablet</b> — the app sees what mpv is playing on your PC. One tap pauses the PC and continues on the tablet.</sub></td>
    <td><sub><b>Home</b> — pairing, your processing chain, and playing a video straight from the tablet.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="assets/screenshots/upscale-bridge-pc.png" alt="PC companion — connection settings" width="70%">
</p>
<p align="center"><sub>The PC companion lives in the tray. Settings shows the address and pairing code for the tablet, plus the buffering controls.</sub></p>

## How it works

```mermaid
flowchart LR
    J[Jellyfin / file / link<br/>on the tablet] -->|play request| A[Upscale Bridge app<br/>Android]
    D[HyperMPV on the PC] -->|Continue on tablet| B
    A -->|source, preset chain,<br/>position, seeks| B[Upscale Bridge engine<br/>Windows]
    B --> V[VapourSynth / TensorRT<br/>upscalers]
    V --> G[GLSL shaders<br/>Anime4K …]
    G --> L[LSFG / RIFE<br/>frame generation]
    L --> E[NVENC 10-bit HEVC]
    E -->|live MKV with original<br/>audio + subtitles| A
```

Audio packets are copied untouched. The selected subtitle track (with its fonts) travels inside the stream, so ASS styling survives.

---

## Requirements

| | |
|---|---|
| **PC** | Windows 10/11 x64, **NVIDIA RTX** GPU (TensorRT presets + NVENC). 8 GB+ VRAM recommended for 4K output. |
| **Player presets** | [HyperMPV](https://github.com/Kristijan1001/HyperMPV) installed (its `vs/` presets, shaders and the bundled `bridge-engine/mpv.exe`). |
| **FFmpeg** | A Vulkan/libplacebo FFmpeg — the one shipped with Jellyfin Server works. |
| **Tablet** | Android with **HEVC Main10 hardware decoding**. Developed on a Samsung Galaxy Tab S10 Ultra. |
| **Network** | Same LAN. 5 GHz Wi-Fi or better; Exact RGB needs far more bandwidth than High quality. |
| **LSFG (optional)** | Your own copy of [Lossless Scaling](https://store.steampowered.com/app/993090/Lossless_Scaling/). Nothing from it is included — the shaders are read from *your* installed `Lossless.dll`. LSFG 4 needs Lossless Scaling 3.3 or newer. |

## Install

1. **Get the release** — from [Releases](https://github.com/Kristijan1001/Upscale-Bridge/releases/latest) download
   `Upscale-Bridge-PC-Windows.zip` and `Upscale-Bridge-Android.apk`.
2. **PC** — extract the zip anywhere, copy `pc/bridge-config.example.json` to `pc/bridge-config.json` and point it at your HyperMPV folder and FFmpeg (see [Configuration](#configuration)). Run **`Upscale Bridge.exe`** — it starts in the tray. Allow it on **private networks** when Windows Firewall asks.
3. **Tablet** — install the APK, open **Upscale Bridge** and enter the address and 6-digit pairing code from the tray app's **Settings**. Pairing is remembered.
4. **Jellyfin** — in Jellyfin for Android choose **External player**, then **Upscale Bridge**.
5. **HyperMPV (optional)** — `Custom_Upscale_Bridge_Handoff.lua` ships with HyperMPV. While something plays on the PC, the tablet app shows a **Continue on tablet** card.

## Configuration

`pc/bridge-config.json` (created from the example; it stays on your PC):

| Key | What it is |
|---|---|
| `mpv_root` | Your HyperMPV folder (the one with `mpv.exe` and `portable_config/`). |
| `ffmpeg_path`, `ffprobe_path` | FFmpeg with Vulkan/libplacebo, e.g. Jellyfin Server's. |
| `jellyfin_base_url`, `allowed_jellyfin_origins` | Your Jellyfin server(s). Only these origins are accepted as Jellyfin sources. |
| `render_ahead_seconds` | Rolling render reserve ahead of playback (30–120 s). |
| `paused_buffer_seconds` | How far ahead it keeps rendering while paused. |
| `playback_cache_seconds` | Tablet read-ahead limit (also capped at 1 GiB). |
| `cache_retain_bytes` | Processed video kept on disk behind playback. |

The buffering values can also be changed live in the tray app's Settings.

---

## Build from source

**PC engine** — plain Python (3.14 in the release). `pc/vendor/pyav` must contain [PyAV](https://github.com/PyAV-Org/PyAV) (`pc/vendor/pyav-dependency.json` lists the version) for the subtitle packet muxer. Tests:

```powershell
python -m unittest discover -s tests -p "test_*.py"
python -m unittest discover -s tests/service -p "test_*.py"
```

Native helpers: `pc/native/lsfg` (LSFG host, CMake + MinGW, `build.ps1`; the changes to its upstream projects are in `pc/native/patches`) and `pc/native/vpp_export.cpp`. `tools/` builds the GPU-enabled `bridge-engine/mpv.exe` (see `tools/MPV_GPU_BUILD.md`).

**Android app** — a fork of [mpv-android](https://github.com/mpv-android/mpv-android) (Kotlin). Needs JDK 17 and the Android SDK/NDK:

```powershell
android\build-candidate.ps1 -BridgeSdk <android-sdk> -BridgeJdk <jdk17>
```

It patches FFmpeg's MediaCodec decoder for lossless P010 output (`android/native-ffmpeg/mediacodec-p010.patch`, prebuilt result in `full-libs/`) and builds the optional on-tablet LSFG library (`android/native-lsfg`). Release signing reads `android/.private/signing.properties` — bring your own keystore.

## More docs

- [`DESKTOP.md`](DESKTOP.md) — the PC tray app and the Continue-on-tablet handoff
- [`LOCAL_LSFG.md`](LOCAL_LSFG.md) — LSFG frame generation on the desktop and tablet: design and measurements
- [`android/BRIDGE_README.md`](android/BRIDGE_README.md) — the Android side: stream contract, decoding, changed sources

## Credits & licenses

- **[mpv-android](https://github.com/mpv-android/mpv-android)** — the Android player this app is built on (MIT, see `android/LICENSE`), plus **[mpv](https://mpv.io/)** and **[FFmpeg](https://ffmpeg.org/)** (LGPL/GPL)
- **[56TR/lsfg-vk-windows](https://github.com/56TR/lsfg-vk-windows)** (GPL-3.0) and **[lsfg-vk](https://github.com/PancakeTAS/lsfg-vk)** (MIT) — the LSFG frame-generation hosts
- **[Lossless Scaling](https://store.steampowered.com/app/993090/Lossless_Scaling/)** — the LSFG shaders, loaded from your own installation
- **[hooke007's mpv_PlayKit](https://github.com/hooke007/MPV_lazy)**, **[vs-mlrt](https://github.com/AmusementClub/vs-mlrt)**, **[Anime4K](https://github.com/bloc97/Anime4K)**, **[PyAV](https://github.com/PyAV-Org/PyAV)** — via HyperMPV
- **LXGW WenKai Mono** — subtitle font (SIL OFL, license next to the font)

Upscale Bridge is released under the **GPL-3.0** (see [`LICENSE`](LICENSE)); bundled third-party parts keep their own licenses.

## More from me

| | |
|---|---|
| 🎬 [**HyperMPV**](https://github.com/Kristijan1001/HyperMPV) | mpv, supercharged — AI upscaling, RIFE/LSFG frame generation, debrid streaming, live chat |
| 📱 [**Upscale Bridge**](https://github.com/Kristijan1001/Upscale-Bridge) | Your PC renders it, your Android tablet plays it — with Continue on tablet from HyperMPV |
| 🖼️ [**Shoko Cover AI Enhancer**](https://github.com/Kristijan1001/Shoko-Cover-AI-Enhancer) | 4× Real-ESRGAN upscaling of anime covers in Shoko Server |
| 🌌 [**Jellyfin Nebula Theme**](https://github.com/Kristijan1001/Jellyfin-Nebula-Theme) | Animated purple theme for Jellyfin |
| 📼 [**Jellyfin VK Videos**](https://github.com/Kristijan1001/Jellyfin-VK-Videos) | Browse and stream VK video playlists in Jellyfin |

<p align="center"><sub>Also by me: <a href="https://github.com/Kristijan1001/HyperMPV"><b>HyperMPV</b></a> — mpv, supercharged.</sub></p>
