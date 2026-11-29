This offscreen helper exports NVIDIA VSR through the same documented Windows
D3D11 video-processor calls and NVIDIA extension layout used by mpv's
`video/filter/vf_d3d11vpp.c`. It creates no window or display capture.

Source: <https://github.com/mpv-player/mpv/blob/master/video/filter/vf_d3d11vpp.c>

`vpp_export.cpp` is supplied under LGPL-2.1-or-later; the license text is in
`COPYING.LGPLv2.1`. The source and `build.ps1` accompany the executable. Build with
Zig C++ on Windows; the optional `-VppZig` parameter selects its executable.

Bridge input is planar `yuv420p10le`, packed into P010 without changing sample
values. Output is full-range BT.709 `x2bgr10le` RGB. VSR runs at the installed
recipe's exact 2x intermediate size before the existing GLSL shader stage.
Fractional frame rates are passed as rational numbers.

TrueHDR remains unavailable. On this PC the driver accepts its extension but
returns SDR pixels, so an accepted HRESULT does not establish working HDR.
