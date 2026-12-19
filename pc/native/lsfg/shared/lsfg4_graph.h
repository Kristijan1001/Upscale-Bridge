/* SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * The LSFG 4 pass graph: which shader of Lossless.dll runs on which images.
 * Pure arithmetic, no graphics API. Both the mpv renderer and the Vulkan host
 * execute this list, so the two cannot drift apart.
 *
 * Per source frame:     analysis passes (mip pyramid, features, motion, masks)
 * Per generated frame:  one generate pass, the only one that knows the time
 */
#ifndef LSFG4_GRAPH_H
#define LSFG4_GRAPH_H

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum lsfg4_format { LSFG4_RGBA8, LSFG4_R8, LSFG4_R16F, LSFG4_RG16F };

enum {
    LSFG4_FIRST_SHADER = 401,       /* resource ids 401..432 */
    LSFG4_NUM_SHADERS = 32,
    LSFG4_SHADER_MIPS = 401,
    LSFG4_SHADER_GENERATE = 404,
    LSFG4_MAX_IN = 13,
    LSFG4_MAX_OUT = 8,
    LSFG4_MAX_IMAGES = 320,
    LSFG4_MAX_PASSES = 400,

    /* Image numbers below zero name things the caller owns. */
    LSFG4_BLACK = -1,               /* any zero-filled texture */
    LSFG4_PREVIOUS = -2,            /* older source frame */
    LSFG4_CURRENT = -3,             /* newer source frame */
    LSFG4_TARGET = -4,              /* generated frame */
    LSFG4_NONE = -5,                /* output that is not written */
};

struct lsfg4_image {
    int w, h;
    enum lsfg4_format format;
};

struct lsfg4_pass {
    int shader;                     /* resource id */
    int num_in, num_out;
    int in[LSFG4_MAX_IN], out[LSFG4_MAX_OUT];
    int groups_x, groups_y;
};

/* Constant buffer of passes 401 and 404. inverse_flow_scale is 1 / flow_scale. */
struct lsfg4_constants {
    uint32_t input_offset[2];
    uint32_t advanced_color_kind;
    uint32_t hdr_support;
    float inverse_flow_scale;
    float timestamp;
    uint32_t pad[2];
};

struct lsfg4_graph {
    int flow_w, flow_h, levels;
    int num_images;                 /* must start out zero-filled */
    struct lsfg4_image images[LSFG4_MAX_IMAGES];
    /* Source frames alternate between two sets of feature images. */
    int num_passes;
    struct lsfg4_pass passes[2][LSFG4_MAX_PASSES];
    struct lsfg4_pass generate;     /* the same for both */
};

/* flow_scale: 0.25 to 1. detect_ui: keep static overlays such as logos and
 * hard subtitles still, as the original does by default. */
bool lsfg4_graph_build(struct lsfg4_graph *g, int width, int height,
                       float flow_scale, bool detect_ui);

#ifdef __cplusplus
}
#endif
#endif
