/* SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * Converts the compute shaders found in the user's own Lossless.dll (Direct3D
 * shader model 5 bytecode) into Vulkan SPIR-V. No shader is shipped with this
 * file; it only translates what is installed on the PC.
 */
#ifndef LSFG_DXBC_H
#define LSFG_DXBC_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Descriptor slots used by the generated SPIR-V (descriptor set 0). */
enum {
    LSFG_DXBC_BINDING_CBUFFER = 0,
    LSFG_DXBC_BINDING_SAMPLER = 16,
    LSFG_DXBC_BINDING_TEXTURE = 32,
    LSFG_DXBC_BINDING_IMAGE = 48,
};

struct lsfg_dxbc_info {
    int cbuffers, samplers, textures, images; /* highest used slot + 1 */
    uint32_t group[3];
};

bool lsfg_dxbc_is(const void *data, size_t size);

/* drop_images: bit N makes writes to image slot N disappear, and with them the
 * slot itself. Returns malloc()ed words, or NULL with err filled in. */
uint32_t *lsfg_dxbc_to_spirv(const void *data, size_t size, uint32_t drop_images,
                             size_t *num_words, struct lsfg_dxbc_info *info,
                             char *err, size_t err_size);

#ifdef __cplusplus
}
#endif
#endif
