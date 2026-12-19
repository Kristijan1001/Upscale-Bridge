/* SPDX-License-Identifier: GPL-3.0-or-later */
#pragma once

#include <stddef.h>
#include <stdint.h>

#if defined(_WIN32)
#  if defined(LSFG_HOST_BUILD)
#    define LSFG_HOST_API __declspec(dllexport)
#  else
#    define LSFG_HOST_API __declspec(dllimport)
#  endif
#else
#  define LSFG_HOST_API __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

typedef struct LSFGHost LSFGHost;

/* Optional diagnostics; all times are accumulated nanoseconds. Enable timing
 * clocks before creating a host with JUB_LSFG_DIAGNOSTICS=1. Counters and memory
 * flags are always available. The existing processing ABI remains version 1. */
typedef struct LSFGHostTimings {
    uint64_t pairs;
    uint64_t resets;
    uint64_t warmup_frames;
    uint64_t pack_ns;
    uint64_t upload_ns;
    uint64_t generate_ns;
    uint64_t readback_ns;
    uint64_t unpack_ns;
    uint64_t warmup_ns;
    uint32_t upload_memory_flags;
    uint32_t readback_memory_flags;
} LSFGHostTimings;

enum LSFGHostPixelType {
    LSFG_HOST_RGBA8 = 0,
    LSFG_HOST_RGBA16F = 1
};

/* DLL path is UTF-8 and points at the user's own Lossless.dll. Nothing is extracted
 * to disk. Width/height are fixed for the context, multiplier is 2..4, and flow
 * scale is 0.25..1.0. RGBA16F also accepts VapourSynth's planar RGBH format.
 * On failure return NULL and write a terminated, UTF-8 error when space permits. */
LSFG_HOST_API LSFGHost* lsfg_host_create(
    const char* dll_path_utf8, int width, int height, int multiplier,
    float flow_scale, int performance_mode, int pixel_type,
    char* error, size_t error_capacity);

/* Which generation of LSFG to run. Both are read from the same Lossless.dll. */
enum LSFGHostAlgorithm {
    LSFG_HOST_LSFG_3_1 = 0,
    LSFG_HOST_LSFG_4 = 1    /* Lossless Scaling 3.3 or newer; ignores performance_mode */
};

/* Same as lsfg_host_create, which always uses LSFG 3.1. */
LSFG_HOST_API LSFGHost* lsfg_host_create_algorithm(
    const char* dll_path_utf8, int width, int height, int multiplier,
    float flow_scale, int performance_mode, int pixel_type, int algorithm,
    char* error, size_t error_capacity);

/* Generate multiplier-1 frames, in increasing temporal order between prev/next.
 * All strides are positive byte strides. Packed rows contain width RGBA pixels;
 * out_phase_stride separates output frames. The alpha channel is not video data.
 * Calls are synchronous and serialized per context. Success returns 1, failure 0.
 * Pairs MUST be sequential; call reset after a seek, scene discontinuity or retry.
 * Do not destroy a context while another thread may still call its API. */
LSFG_HOST_API int lsfg_host_process_pair(
    LSFGHost* host, const void* prev, ptrdiff_t prev_stride,
    const void* next, ptrdiff_t next_stride, void* out,
    ptrdiff_t out_stride, size_t out_phase_stride,
    char* error, size_t error_capacity);

/* Native planar adapter. Input planes are R,G,B. Output pointers and byte strides
 * are flattened phase-major: phase0 R,G,B, then phase1 R,G,B, etc. Samples are
 * uint8_t for RGBA8 or IEEE binary16 bit patterns for RGBA16F. Padding is preserved.
 * Sources are never modified. Alpha is synthesized internally as 1.0. */
LSFG_HOST_API int lsfg_host_process_planar(
    LSFGHost* host,
    const void* const prev_planes[3], const ptrdiff_t prev_strides[3],
    const void* const next_planes[3], const ptrdiff_t next_strides[3],
    void* const out_planes[], const ptrdiff_t out_strides[],
    char* error, size_t error_capacity);

/* ABI 2. Same as lsfg_host_process_planar, except that a nonzero `continuing`
 * asserts prev is the next frame of the immediately preceding successful call
 * on this context, with no reset in between. That frame is still resident on
 * the GPU, so only next is staged and uploaded (half the transfer work). The
 * host ignores `continuing` when it has no resident frame (first pair, reset or
 * an earlier failure), so passing it is always safe for a sequential caller. */
LSFG_HOST_API int lsfg_host_process_planar_sequential(
    LSFGHost* host,
    const void* const prev_planes[3], const ptrdiff_t prev_strides[3],
    const void* const next_planes[3], const ptrdiff_t next_strides[3], int continuing,
    void* const out_planes[], const ptrdiff_t out_strides[],
    char* error, size_t error_capacity);

/* ABI 2. Callback staging for callers that convert formats themselves.
 * stage(user, which, packed, row_bytes) must fill one complete packed RGBA frame
 * of the context's pixel type: which 0 = previous, 1 = next. It is called for
 * previous only when that frame is not already resident (see `continuing`).
 * read(user, phase, packed, row_bytes) then receives each generated frame in
 * temporal order; the memory is valid only during that call. Callbacks run on
 * the calling thread with the context serialized. */
typedef void (*LSFGHostStage)(void* user, int which, uint8_t* packed, size_t row_bytes);
typedef void (*LSFGHostRead)(void* user, int phase, const uint8_t* packed, size_t row_bytes);
LSFG_HOST_API int lsfg_host_process_staged(
    LSFGHost* host, int continuing, LSFGHostStage stage, LSFGHostRead read, void* user,
    char* error, size_t error_capacity);

/* Discard temporal history, retaining compiled shaders and the Vulkan devices.
 * A reset also recovers a context after a processing error. */
LSFG_HOST_API int lsfg_host_reset(LSFGHost* host, char* error, size_t error_capacity);
LSFG_HOST_API void lsfg_host_destroy(LSFGHost* host);
LSFG_HOST_API uint32_t lsfg_host_abi_version(void);
LSFG_HOST_API int lsfg_host_get_timings(LSFGHost* host, LSFGHostTimings* timings,
                                      size_t timings_capacity);

#ifdef __cplusplus
}
#endif
