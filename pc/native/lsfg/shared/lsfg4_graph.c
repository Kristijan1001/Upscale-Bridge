/* SPDX-License-Identifier: LGPL-2.1-or-later */
#include "lsfg4_graph.h"

#include <stdarg.h>
#include <string.h>

enum { MAX_LEVELS = 10, MIPS_IN_FIRST_PASS = 7, FINE_LEVELS = 3 };

struct builder {
    struct lsfg4_graph *g;
    int parity;
    bool failed;
};

static int shift_up(int v, int s)
{
    int r = (int)(((int64_t)v + (1 << s) - 1) >> s);
    return r < 1 ? 1 : r;
}

/* Image at 1/2^s of the flow resolution. */
static int image(struct builder *b, int s, enum lsfg4_format format)
{
    struct lsfg4_graph *g = b->g;
    if (g->num_images == LSFG4_MAX_IMAGES) {
        b->failed = true;
        return LSFG4_BLACK;
    }
    g->images[g->num_images] = (struct lsfg4_image){shift_up(g->flow_w, s), shift_up(g->flow_h, s), format};
    return g->num_images++;
}

static struct lsfg4_pass *begin(struct builder *b, int shader)
{
    static struct lsfg4_pass spare;
    struct lsfg4_graph *g = b->g;
    struct lsfg4_pass *p = &spare;
    if (g->num_passes < LSFG4_MAX_PASSES)
        p = &g->passes[b->parity][g->num_passes++];
    else
        b->failed = true;
    memset(p, 0, sizeof(*p));
    p->shader = shader;
    return p;
}

static void in(struct lsfg4_pass *p, int n, const int *images)
{
    for (int i = 0; i < n && p->num_in < LSFG4_MAX_IN; i++)
        p->in[p->num_in++] = images[i];
}

static void in1(struct lsfg4_pass *p, int image_id)
{
    in(p, 1, &image_id);
}

/* Sets the outputs and covers the first one with groups of gw x gh. */
static void out(struct builder *b, struct lsfg4_pass *p, int n, const int *images, int gw, int gh)
{
    for (int i = 0; i < n && p->num_out < LSFG4_MAX_OUT; i++)
        p->out[p->num_out++] = images[i];
    const struct lsfg4_image *o = &b->g->images[images[0]];
    p->groups_x = (o->w + gw - 1) / gw;
    p->groups_y = (o->h + gh - 1) / gh;
}

static void simple(struct builder *b, int shader, int ni, const int *i, int no, const int *o, int gh)
{
    struct lsfg4_pass *p = begin(b, shader);
    in(p, ni, i);
    out(b, p, no, o, 8, gh);
}

/* Back to the finer grid, 2 or 4 images. The shader always has four slots. */
static void upsample(struct builder *b, int n, const int *i, const int *o)
{
    struct lsfg4_pass *p = begin(b, 432);
    in(p, n, i);
    for (int k = n; k < 4; k++)
        in1(p, LSFG4_BLACK);
    out(b, p, n, o, 8, 4);
    for (int k = n; k < 4; k++)
        p->out[p->num_out++] = LSFG4_NONE;
}

bool lsfg4_graph_build(struct lsfg4_graph *g, int width, int height, float flow_scale, bool detect_ui)
{
    if (width < 16 || height < 16 || width > 16384 || height > 16384 ||
        !(flow_scale >= 0.25f && flow_scale <= 1.0f))
        return false;

    struct builder b = {.g = g};
    memset(g, 0, sizeof(*g));
    g->flow_w = (int)((float)width * flow_scale);
    g->flow_h = (int)((float)height * flow_scale);

    /* As many levels as leave at least two texels on the short side. */
    int shorter = g->flow_w < g->flow_h ? g->flow_w : g->flow_h, n = MAX_LEVELS;
    while (n > 1 && shift_up(shorter, n + 1) < 2)
        n--;
    g->levels = n;
    if (n <= FINE_LEVELS)
        return false;

    int mip[MAX_LEVELS], feature[MAX_LEVELS][2][4], half[2][2], tmp[MAX_LEVELS + 3][8];
    int flow[MAX_LEVELS + 1][2], fine[FINE_LEVELS + 1][2];
    int mask_a[MAX_LEVELS + 1][2], mask_b[MAX_LEVELS + 1][2];
    int ui_mask = LSFG4_BLACK, ui_state = LSFG4_BLACK, weight[2];

    for (int l = 0; l < n; l++) {
        mip[l] = image(&b, l, LSFG4_RGBA8);
        for (int i = 0; i < 8; i++)
            feature[l][i / 4][i % 4] = image(&b, l + 2, LSFG4_RGBA8);
    }
    for (int i = 0; i < 4; i++)
        half[i / 2][i % 2] = image(&b, 1, LSFG4_RGBA8);
    for (int s = 1; s <= n + 2; s++) {
        for (int i = 0; i < (s == 1 ? 4 : 8); i++)
            tmp[s][i] = image(&b, s, LSFG4_RGBA8);
    }
    for (int d = 0; d < 2; d++) {
        for (int l = 0; l < n; l++) {
            flow[l][d] = image(&b, l + 2, LSFG4_RG16F);
            mask_a[l][d] = image(&b, l + 2, LSFG4_R16F);
            mask_b[l][d] = image(&b, l + 2, LSFG4_R16F);
        }
        for (int l = 0; l < FINE_LEVELS; l++)
            fine[l][d] = image(&b, l + 2, LSFG4_RG16F);
        weight[d] = image(&b, 2, LSFG4_R16F);
        /* The coarsest level has nothing to refine. */
        flow[n][d] = fine[FINE_LEVELS][d] = mask_a[n][d] = mask_b[n][d] = LSFG4_BLACK;
    }
    if (detect_ui) {
        ui_mask = image(&b, 1, LSFG4_R8);
        ui_state = image(&b, 1, LSFG4_R16F);
    }
    if (b.failed)
        return false;

    for (b.parity = 0; b.parity < 2; b.parity++) {
        const int now = b.parity, before = 1 - b.parity;
        struct lsfg4_pass *p;
        g->num_passes = 0;

        /* Mip pyramid. Slot 0 would be a plain copy of the source frame. */
        p = begin(&b, LSFG4_SHADER_MIPS);
        in1(p, LSFG4_CURRENT);
        p->out[p->num_out++] = LSFG4_NONE;
        for (int l = 0; l < MIPS_IN_FIRST_PASS; l++)
            p->out[p->num_out++] = l < n ? mip[l] : LSFG4_NONE;
        p->groups_x = shift_up(g->flow_w, 6);
        p->groups_y = shift_up(g->flow_h, 6);
        if (n > MIPS_IN_FIRST_PASS) {
            p = begin(&b, 402);
            in1(p, mip[MIPS_IN_FIRST_PASS - 1]);
            for (int l = MIPS_IN_FIRST_PASS; l < MAX_LEVELS; l++)
                p->out[p->num_out++] = l < n ? mip[l] : LSFG4_NONE;
            p->groups_x = shift_up(g->flow_w, 9);
            p->groups_y = shift_up(g->flow_h, 9);
        }

        /* Features of the new frame, coarse to fine. */
        for (int l = n - 1; l >= 0; l--) {
            int *t = tmp[l + 1], *u = tmp[l + 2], *keep = l ? t + 4 : half[now];
            simple(&b, 416, 1, &mip[l], 2, t, 8);
            simple(&b, 417, 2, t, 2, t + 2, 8);
            simple(&b, 418, 4, t, 2, keep, 8);
            simple(&b, 419, 2, keep, 4, u, 8);
            p = begin(&b, 420);
            in(p, 2, keep);
            in(p, 4, u);
            out(&b, p, 4, u + 4, 8, 8);
            simple(&b, 421, 4, u + 4, 4, feature[l][now], 8);
        }

        if (detect_ui) {
            const int result[2] = {ui_mask, ui_state};
            p = begin(&b, 427);
            in(p, 2, half[before]);
            in(p, 2, half[now]);
            out(&b, p, 2, tmp[1], 8, 8);
            p = begin(&b, 428);
            in(p, 2, tmp[1]);
            in1(p, ui_state);                   /* what earlier frames concluded */
            out(&b, p, 2, tmp[2] + 2, 8, 8);
            simple(&b, 429, 2, tmp[2] + 2, 2, tmp[2], 8);
            simple(&b, 430, 2, tmp[2], 2, tmp[2] + 2, 8);
            simple(&b, 431, 2, tmp[2] + 2, 2, result, 8);
        }

        /* Motion in both directions, coarse to fine. */
        for (int l = n - 1; l >= 0; l--) {
            int *t = tmp[l + 2], *u = tmp[l + 3];
            const bool is_fine = l < FINE_LEVELS;
            for (int d = 0; d < 2; d++) {
                p = begin(&b, 405);
                in(p, 4, feature[l][d ? now : before]);
                in(p, 4, feature[l][d ? before : now]);
                in1(p, flow[l + 1][d]);
                out(&b, p, 3, t, 8, 4);
                simple(&b, 406, 3, t, 4, u, 4);
                simple(&b, 407, 4, u, 4, u + 4, 4);
                simple(&b, 408, 4, u + 4, 4, u, 4);
                simple(&b, 409, 4, u, 4, u + 4, 4);
                upsample(&b, 4, u + 4, t);
                p = begin(&b, 410);
                in(p, 4, t);
                in1(p, flow[l + 1][d]);
                out(&b, p, 1, &flow[l][d], 8, 4);
            }
            for (int d = 0; is_fine && d < 2; d++) {
                p = begin(&b, 411);
                in(p, 4, feature[l][d ? now : before]);
                in(p, 4, feature[l][d ? before : now]);
                in1(p, fine[l + 1][d]);
                out(&b, p, 4, t, 8, 4);
                simple(&b, 412, 4, t, 4, u, 4);
                simple(&b, 413, 4, u, 4, u + 4, 4);
                simple(&b, 414, 4, u + 4, 4, u, 4);
                upsample(&b, 4, u, t);
                p = begin(&b, 415);
                in(p, 4, t);
                in1(p, fine[l + 1][d]);
                out(&b, p, 1, &fine[l][d], 8, 4);
            }
            for (int d = 0; d < 2; d++) {
                const int result[2] = {mask_a[l][d], mask_b[l][d]};
                p = begin(&b, 422);
                in(p, 4, feature[l][d ? now : before]);
                in(p, 4, feature[l][d ? before : now]);
                in1(p, flow[l][d]);
                in1(p, is_fine ? fine[l][d] : LSFG4_BLACK);
                out(&b, p, 2, t, 8, 4);
                simple(&b, 423, 2, t, 2, u, 4);
                simple(&b, 424, 2, u, 2, u + 2, 4);
                simple(&b, 425, 2, u + 2, 2, u, 4);
                upsample(&b, 2, u, t);
                p = begin(&b, 426);
                in(p, 2, t);
                in1(p, mask_a[l + 1][d]);
                in1(p, mask_b[l + 1][d]);
                out(&b, p, 2, result, 8, 4);
            }
        }
        p = begin(&b, 403);
        in(p, 2, fine[0]);
        in(p, 2, mask_b[0]);
        out(&b, p, 2, weight, 16, 16);
    }

    struct lsfg4_pass *p = &g->generate;
    p->shader = LSFG4_SHADER_GENERATE;
    in1(p, LSFG4_PREVIOUS);
    in1(p, LSFG4_CURRENT);
    in(p, 2, flow[0]);
    in(p, 2, fine[0]);
    in(p, 2, mask_a[0]);
    in(p, 2, mask_b[0]);
    in(p, 2, weight);
    in1(p, ui_mask);
    p->out[p->num_out++] = LSFG4_TARGET;
    p->groups_x = (width + 15) / 16;
    p->groups_y = (height + 15) / 16;
    return !b.failed;
}
