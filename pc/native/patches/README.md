# Source changes to the projects this one builds on

The native programs here and HyperMPV's `mpv.exe` contain modified code from three
open-source projects. Each patch applies with `git apply` on the commit named here.

| Patch | Project | Commit | Used in |
|---|---|---|---|
| `mpv-lsfg-vk.patch` | [ArcheyChen/mpv-lsfg-vk](https://github.com/ArcheyChen/mpv-lsfg-vk) (mpv) | `edbea27` | HyperMPV's `mpv.exe` |
| `lsfg-vk-windows.patch` | [56TR/lsfg-vk-windows](https://github.com/56TR/lsfg-vk-windows) | `b03458e` | `jub_lsfg_host.dll`, `jub_lsfg_pipe.exe` |
| `lsfg-vk-android.patch` | [FrankBarretta/lsfg-vk-android](https://github.com/FrankBarretta/lsfg-vk-android) | `3e89e54` | the tablet app's `libjub_local_lsfg.so` |

The build scripts expect the patched checkouts in `research/mpv-lsfg-vk`,
`research/lsfg-vk-windows` and `research/lsfg-vk-android`. The patches keep the
licenses of their projects. `../lsfg/shared` holds the parts that are new: the
Direct3D shader translator and the LSFG 4 pass list.
