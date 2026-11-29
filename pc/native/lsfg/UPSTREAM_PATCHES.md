# LSFG backend provenance and local patches

The native video host links the GPL-3.0-or-later backend/common source from
[56TR/lsfg-vk-windows](https://github.com/56TR/lsfg-vk-windows), checked out at
`b03458e44eb5cc5a87537b3743f52617974e2389` under `research/lsfg-vk-windows`.
Preserve its license, source and copyright notices when packaging the host.
Lossless Scaling shaders remain in the user's installed `Lossless.dll`; they are
read into memory at runtime and are not included in this source or distribution.

Local patches applied on 2026-10-23:

1. `lsfg-vk-backend/src/lsfgvk.cpp`: give the constant 4x4 black image transfer
   destination usage and explicitly upload 64 zero bytes while constructing each
   context. Vulkan allocations have undefined contents. This input is used on
   every frame and cannot be corrected by warming the temporal history.
2. `lsfg-vk-common/src/vulkan/command_buffer.cpp`: add a transfer-write to
   compute-read image barrier after buffer-to-image uploads, making initialized
   data visible before the shader chain reads it.
3. The same file: only access `waitValues.back()` / `signalValues.back()` when a
   timeline semaphore was actually supplied. Generic submissions may have empty
   semaphore vectors, and `.back()` on an empty vector is undefined behavior.
4. `lsfg-vk-common/src/vulkan/vulkan.cpp`: query and enable the Vulkan 1.0 core
   feature `shaderStorageImageExtendedFormats`. Read-only inspection of the
   installed 3.2.2 shader resources 353 and 377 confirms SPIR-V capability 49
   (`StorageImageExtendedFormats`). Physical support alone is insufficient when
   the feature is not enabled on the logical device. Unsupported GPUs fail with
   an explicit requirement instead of failing later during pipeline creation.

Build with this patched checkout through `pc/native/lsfg/CMakeLists.txt`; building
from an unmodified remote checkout loses these fixes. The host itself lives in
`lsfg_host.cpp` and exposes the C ABI documented in `lsfg_host.h`.

Host correction applied on 2026-10-24: readback staging selects a compatible
`HOST_VISIBLE | HOST_COHERENT | HOST_CACHED` memory type when one exists. The
original first-visible-type selection chose uncached memory on the RTX 5080;
millions of small RGB planar reads took roughly 0.7 seconds per 1080p source
pair despite the LSFG GPU work completing quickly. Upload staging still permits
write-combined memory. If cached coherent readback is unavailable, one contiguous
copy into CPU memory precedes deinterleaving. No image precision, shader quality,
resolution, interpolation phase or original-frame behavior changes. The optional
`lsfg_host_get_timings` export reports stage times without changing ABI version 1
or the existing frame-processing calls.
