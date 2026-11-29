# Native GPU MPV candidate: reproducible Windows build

This builds the patched `research/mpv-lsfg-vk` renderer into an isolated desktop player. The verified candidate is promoted into normal PlayKit `mpv.exe` by `install-mpv-gpu.ps1`; the Bridge uses its preserved original `bridge-engine/mpv.exe`. Root-relative paths below refer to this project, currently `C:\Library\General\Utilities\Programs\Shoko\Jellyfin\Jellyfin Upscale Bridge`.

## Inputs and isolation

- MPV fork base: `edbea27756ab248a7e40bf5a009bb64abfe79418`, plus the local cadence/range/reset patches documented in `pc/native/lsfg-gpu/`.
- Existing portable LLVM-MinGW toolchain: `.private/toolchains/llvm-mingw-20261020-ucrt-x86_64`. Official archive SHA256: `fd5462b7f5d93b2ff981fcd3f9c7e427e47f3203c64ea91c27bcc444eebd74cd`.
- Native Python 3.13: `C:\Users\Kristijan1001\AppData\Local\Programs\Python\Python313\python.exe`.
- Existing Ninja: `C:\Tools\android-sdk\cmake\3.31.6\bin\ninja.exe`.
- Isolated Python build packages: Meson 1.12.1 and zstandard 0.25.0. They are installed only under `.private/toolchains/mpv-gpu-deps/python`; system Python packages remain unchanged.
- `tools/mpv-gpu-packages.lock.json` pins official UCRT64 dependency package filenames, versions and SHA256. Each downloaded package is verified before extraction. The package snapshot includes FFmpeg 9.0.2, libplacebo 7.360.1, LuaJIT, MuJS, shaderc, SPIRV-Cross and the Windows headers.
- No system package installation, global PATH edits, or release publication is performed.

## Build commands

Run from this project directory in PowerShell. Existing downloaded wheels and dependencies may be reused.

```powershell
$taskPython='C:\Users\Kristijan1001\AppData\Local\Programs\Python\Python313\python.exe'
$taskDeps=Join-Path (Get-Location) '.private\toolchains\mpv-gpu-deps'
& $taskPython -m pip download --only-binary=:all: --dest (Join-Path $taskDeps 'wheels') 'meson==1.12.1' 'zstandard==0.25.0'
& $taskPython -m pip install --no-index --find-links (Join-Path $taskDeps 'wheels') --target (Join-Path $taskDeps 'python') 'meson==1.12.1' 'zstandard==0.25.0'
$env:PYTHONPATH=Join-Path $taskDeps 'python'
& $taskPython tools/prepare-mpv-gpu-build.py --download --extract
powershell -NoProfile -ExecutionPolicy Bypass -File tools/build-mpv-gpu.ps1 -Jobs 12
& $taskPython tools/package-mpv-gpu.py
```

The build helper recreates native compiler paths from its own current location. If Meson's recorded source/build location differs after the project has moved, it validates both absolute paths under this project's `.private` directory and preserves the old build as `mpv-gpu-build-relocated-<timestamp>` before configuring a fresh build. It does not reuse an old absolute-path cache. Generated `CONFIGURATION` strings use forward slashes, preventing Windows paths such as `\Utilities` from becoming invalid C escapes.

The dependency script uses the checked-in lock. Deliberately revising dependencies requires updating that lock, rather than silently replacing versions during a rebuild. Archived official package downloads may eventually need an official archive/mirror if removed from the current repository.

## Outputs and existing runtime

- Build executable: `.private/mpv-gpu-build/mpv.exe` and `mpv.com`.
- Portable candidate: `.private/mpv-gpu-candidate/`.
- `BUILDINFO.json`: SHA256 and size of every packaged executable/DLL; source base revision; external/system dependency inventory.
- `packages.lock.json`: the exact official dependency snapshot used for that package.
- `licenses/`: MPV and bundled official dependency license notices.

`tools/package-mpv-gpu.py` recursively inspects PE imports and copies only the required non-system DLLs from the isolated dependency/compiler directories. An unresolved non-system DLL is an error. The one intentional external dependency is the existing PlayKit `VSScript.dll`.

The VS headers are development inputs only. The helper creates a one-symbol import library for `getVSScriptAPI` in **VSScript.dll**, keeping the existing PlayKit Python 3.14 / VapourSynth R73 / ONNX plugins at runtime. It does not substitute MSYS2's separate VapourSynth/Python runtime. For isolated testing, include the real PlayKit directory in PATH, use PlayKit as the working directory, and set its existing portable_config as the config directory. Normal deployment copies the native executable and required runtime DLLs directly into PlayKit; it preserves the existing ABI-compatible libffi and pins Bridge exports to the original engine. Do not copy `VSScript.dll` alone into the candidate folder: its existing adjacent Python environment must remain available.

No Lossless Scaling DLL, extracted proprietary shader asset, user media, or authentication data is included in this package. The renderer reads the user's installed Lossless Scaling shader DLL at runtime.

## Feature comparison and validation limits

The candidate retains the installed player's LuaJIT, JavaScript/MuJS, VapourSynth, libass, audio/video filters, NVDEC/CUDA interop, D3D11/D3D9, OpenGL, Vulkan, WASAPI, Windows media controls (SMTC), AMF, DVD navigation, Blu-ray, archive, Rubber Band, LCMS, zimg and subtitle character detection support.

The original build also enables **subrandr**, an optional SRV3/WebVTT subtitle renderer that is not available in the official MSYS2 binary dependency repository. This candidate does not include it. Core ASS/SRT subtitle rendering remains available. Restoring this specific optional renderer would require an additional Rust source build. The candidate is a release build; the original's debug feature flag is not retained.

Startup/version and recursive DLL closure were verified for the final package. A focused real-GPU synthetic LSFG test passed separately before the final SMTC/AMF/DVD feature rebuild. Combined ESRGAN + LSFG and real playback validation are recorded separately by the renderer task; a successful build is not proof of their throughput or visual correctness.
