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

Local patches applied on 2026-12-19 (Lossless Scaling 3.3 and LSFG 4):

1. `shader_registry.cpp`: when the SPIR-V bank is missing, translate the Direct3D
   shader of the same number with `pc/native/lsfg/shared/lsfg_dxbc.c`.
2. New `lsfg-vk-backend/src/lsfg4/`: LSFG 4 on the pass list of
   `shared/lsfg4_graph.c`. `lsfgvk.cpp` now has an abstract context with a 3.1 and
   a 4 implementation, selected per instance (`Algorithm`).
3. `lsfgvk.cpp`: the first gamma and first delta stage of LSFG 3.1 get constants
   with `firstIter` / `firstIterS` set, as the original does.
4. `command_buffer.cpp`: a dispatch with one global memory barrier, and clearing a
   new image to zero.
5. `vulkan.cpp`: enable `shaderStorageImageWriteWithoutFormat`; translated shaders
   leave the output format to the image view.
