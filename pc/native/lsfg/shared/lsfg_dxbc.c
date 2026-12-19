/* SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * Shader model 5 (TPF) compute shader to SPIR-V translation, limited to the
 * instructions the LSFG 3.1 and LSFG 4 shaders use. Anything else is reported
 * as an error instead of being guessed at.
 *
 * Temporary registers are float vec4 variables; integer instructions bitcast.
 * Minimum-precision hints are ignored, so all arithmetic is 32-bit.
 */
#include "lsfg_dxbc.h"

#include <setjmp.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* ---- SPIR-V numbers (public Khronos specification) ---- */
enum {
    SpvName = 5, SpvExtInstImport = 11, SpvExtInst = 12, SpvMemoryModel = 14, SpvEntryPoint = 15,
    SpvExecutionMode = 16, SpvCapability = 17, SpvTypeVoid = 19, SpvTypeBool = 20, SpvTypeInt = 21,
    SpvTypeFloat = 22, SpvTypeVector = 23, SpvTypeImage = 25, SpvTypeSampler = 26,
    SpvTypeSampledImage = 27, SpvTypeArray = 28, SpvTypeStruct = 30, SpvTypePointer = 32,
    SpvTypeFunction = 33, SpvConstant = 43, SpvConstantComposite = 44, SpvFunction = 54,
    SpvFunctionEnd = 56, SpvVariable = 59, SpvLoad = 61, SpvStore = 62, SpvAccessChain = 65,
    SpvDecorate = 71, SpvMemberDecorate = 72, SpvVectorShuffle = 79, SpvCompositeConstruct = 80,
    SpvCompositeExtract = 81, SpvSampledImage = 86, SpvImageSampleExplicitLod = 88,
    SpvImageFetch = 95, SpvImageWrite = 99, SpvImageQuerySizeLod = 103, SpvImageQuerySize = 104, SpvConvertFToU = 109,
    SpvConvertFToS = 110, SpvConvertSToF = 111, SpvConvertUToF = 112, SpvBitcast = 124,
    SpvSNegate = 126, SpvFNegate = 127, SpvIAdd = 128, SpvFAdd = 129, SpvIMul = 132, SpvFMul = 133,
    SpvUDiv = 134, SpvFDiv = 136, SpvUMod = 137, SpvDot = 148, SpvSelect = 169, SpvIEqual = 170,
    SpvINotEqual = 171, SpvUGreaterThanEqual = 174, SpvSGreaterThanEqual = 175, SpvULessThan = 176,
    SpvSLessThan = 177, SpvFOrdEqual = 180, SpvFUnordNotEqual = 183, SpvFOrdLessThan = 184,
    SpvFOrdGreaterThanEqual = 190, SpvShiftRightLogical = 194, SpvShiftRightArithmetic = 195,
    SpvShiftLeftLogical = 196, SpvBitwiseOr = 197, SpvBitwiseXor = 198, SpvBitwiseAnd = 199,
    SpvNot = 200, SpvBitFieldInsert = 201, SpvBitFieldUExtract = 203, SpvControlBarrier = 224,
    SpvSelectionMerge = 247, SpvLabel = 248, SpvBranch = 249, SpvBranchConditional = 250,
    SpvReturn = 253,
};
enum {
    GlslRoundEven = 2, GlslTrunc = 3, GlslFAbs = 4, GlslFloor = 8, GlslCeil = 9, GlslFract = 10,
    GlslExp2 = 29, GlslLog2 = 30, GlslSqrt = 31, GlslInverseSqrt = 32, GlslFMin = 37,
    GlslUMin = 38, GlslSMin = 39, GlslFMax = 40, GlslUMax = 41, GlslSMax = 42, GlslFClamp = 43,
};
enum {
    ClassUniformConstant = 0, ClassInput = 1, ClassUniform = 2, ClassWorkgroup = 4,
    ClassPrivate = 6, ClassFunction = 7,
};
enum {
    DecoBlock = 2, DecoArrayStride = 6, DecoBuiltIn = 11, DecoNonReadable = 25, DecoBinding = 33,
    DecoDescriptorSet = 34, DecoOffset = 35,
};

/* ---- shader model 5 numbers ---- */
enum {
    OP_ADD = 0, OP_AND = 1, OP_DIV = 14, OP_DP2 = 15, OP_DP3 = 16, OP_DP4 = 17, OP_ELSE = 18,
    OP_ENDIF = 21, OP_EQ = 24, OP_EXP = 25, OP_FRC = 26, OP_FTOI = 27, OP_FTOU = 28, OP_GE = 29,
    OP_IADD = 30, OP_IF = 31, OP_IEQ = 32, OP_IGE = 33, OP_ILT = 34, OP_IMAD = 35, OP_IMAX = 36,
    OP_IMIN = 37, OP_IMUL = 38, OP_INE = 39, OP_INEG = 40, OP_ISHL = 41, OP_ISHR = 42, OP_ITOF = 43,
    OP_LD = 45, OP_LOG = 47, OP_LT = 49, OP_MAD = 50, OP_MIN = 51, OP_MAX = 52, OP_CUSTOMDATA = 53,
    OP_MOV = 54, OP_MOVC = 55, OP_MUL = 56, OP_NE = 57, OP_NOP = 58, OP_NOT = 59, OP_OR = 60,
    OP_RESINFO = 61, OP_RET = 62, OP_ROUND_NE = 64, OP_ROUND_NI = 65, OP_ROUND_PI = 66,
    OP_ROUND_Z = 67, OP_RSQ = 68, OP_SAMPLE_L = 72, OP_SQRT = 75, OP_UDIV = 78, OP_ULT = 79,
    OP_UGE = 80, OP_UMAX = 83, OP_UMIN = 84, OP_USHR = 85, OP_UTOF = 86, OP_XOR = 87,
    OP_DCL_RESOURCE = 88, OP_DCL_CBUFFER = 89, OP_DCL_SAMPLER = 90, OP_DCL_INPUT = 95,
    OP_DCL_TEMPS = 104, OP_DCL_FLAGS = 106, OP_UBFE = 138, OP_BFI = 140, OP_DCL_GROUP = 155,
    OP_DCL_UAV = 156, OP_DCL_TGSM = 160, OP_STORE_UAV = 164, OP_LD_STRUCT = 167,
    OP_STORE_STRUCT = 168, OP_SYNC = 190,
};
enum {
    OPERAND_TEMP = 0, OPERAND_IMM32 = 4, OPERAND_SAMPLER = 6, OPERAND_RESOURCE = 7,
    OPERAND_CBUFFER = 8, OPERAND_ICB = 9, OPERAND_NULL = 13, OPERAND_UAV = 30, OPERAND_TGSM = 31,
    OPERAND_THREAD_ID = 32, OPERAND_GROUP_ID = 33, OPERAND_ID_IN_GROUP = 34,
};

struct words { uint32_t *d; size_t n, cap; };

struct operand {
    int type, dims, comps;       /* comps: 0, 1 or 4 */
    uint8_t mask, swz[4];
    bool neg, abs;
    uint32_t index[3];
    bool rel;                    /* the last index adds a temp component */
    uint32_t rel_reg, rel_comp;
    uint32_t imm[4];
};

enum kind { K_FLOAT, K_UINT, K_INT, K_BOOL };

struct constant { uint32_t type, bits, id; };
struct composite { uint32_t type, parts[4], id; };

struct conv {
    uint32_t *tokens;
    const uint32_t *tok, *end;
    struct words out, names, deco, types, code;
    uint32_t next_id, main_id, glsl;
    uint32_t t_void, t_fn, t_vec[4][5], t_texture, t_image, t_combined, t_sampler;
    uint32_t ptr_input, ptr_temp, ptr_temp_comp, ptr_cb_comp, ptr_shared, ptr_icb_comp;
    struct constant *consts;
    size_t num_consts;
    struct composite *comps;
    size_t num_comps;
    uint32_t temps[64];
    int num_temps;
    uint32_t cb[4], smp[4], tex[16], img[16], icb;
    uint32_t in_thread, in_local, in_group;
    uint32_t shared[2], shared_stride[2];
    uint32_t drop;
    struct lsfg_dxbc_info info;
    struct { uint32_t other, merge; bool has_else; } ifs[16];
    int num_ifs;
    bool in_body, returned;
    char *err;
    size_t err_size;
    jmp_buf fail;
};

static void die(struct conv *c, const char *fmt, ...)
{
    if (c->err && c->err_size) {
        va_list ap;
        va_start(ap, fmt);
        vsnprintf(c->err, c->err_size, fmt, ap);
        va_end(ap);
    }
    longjmp(c->fail, 1);
}

static void put(struct conv *c, struct words *w, uint32_t v)
{
    if (w->n == w->cap) {
        size_t cap = w->cap ? w->cap * 2 : 1024;
        uint32_t *d = (uint32_t *)realloc(w->d, cap * sizeof(*d));
        if (!d)
            die(c, "out of memory");
        w->d = d;
        w->cap = cap;
    }
    w->d[w->n++] = v;
}

static void emit_list(struct conv *c, struct words *w, int op, int n, const uint32_t *args)
{
    put(c, w, (uint32_t)(n + 1) << 16 | (uint32_t)op);
    for (int i = 0; i < n; i++)
        put(c, w, args[i]);
}

/* EMIT(where, opcode, operands...) */
#define EMIT(w, op, ...) do {                                             \
        const uint32_t args_[] = {__VA_ARGS__};                           \
        emit_list(c, (w), (op), (int)(sizeof(args_) / sizeof(*args_)), args_); \
    } while (0)

static size_t string_words(const char *s)
{
    return strlen(s) / 4 + 1;
}

static void put_string(struct conv *c, struct words *w, const char *s)
{
    size_t len = strlen(s);
    for (size_t i = 0; i < string_words(s); i++) {
        uint32_t v = 0;
        for (size_t k = 0; k < 4 && i * 4 + k < len; k++)
            v |= (uint32_t)(uint8_t)s[i * 4 + k] << (8 * k);
        put(c, w, v);
    }
}

static void set_name(struct conv *c, uint32_t id, const char *s)
{
    put(c, &c->names, (uint32_t)(2 + string_words(s)) << 16 | SpvName);
    put(c, &c->names, id);
    put_string(c, &c->names, s);
}

/* ---- types and constants ---- */
static uint32_t vec_type(struct conv *c, enum kind k, int n)
{
    if (c->t_vec[k][n])
        return c->t_vec[k][n];
    uint32_t scalar = n > 1 ? vec_type(c, k, 1) : 0;
    uint32_t id = c->next_id++;
    c->t_vec[k][n] = id;
    if (n > 1)
        EMIT(&c->types, SpvTypeVector, id, scalar, (uint32_t)n);
    else if (k == K_FLOAT)
        EMIT(&c->types, SpvTypeFloat, id, 32);
    else if (k == K_BOOL)
        EMIT(&c->types, SpvTypeBool, id);
    else
        EMIT(&c->types, SpvTypeInt, id, 32, k == K_INT);
    return id;
}

static uint32_t const_scalar(struct conv *c, enum kind k, uint32_t bits)
{
    uint32_t type = vec_type(c, k, 1);
    for (size_t i = 0; i < c->num_consts; i++) {
        if (c->consts[i].type == type && c->consts[i].bits == bits)
            return c->consts[i].id;
    }
    struct constant *list = (struct constant *)realloc(c->consts, (c->num_consts + 1) * sizeof(*list));
    if (!list)
        die(c, "out of memory");
    c->consts = list;
    struct constant *e = &list[c->num_consts++];
    e->type = type;
    e->bits = bits;
    e->id = c->next_id++;
    EMIT(&c->types, SpvConstant, type, e->id, bits);
    return e->id;
}

static uint32_t const_vec(struct conv *c, enum kind k, int n, const uint32_t *bits)
{
    if (n == 1)
        return const_scalar(c, k, bits[0]);
    uint32_t type = vec_type(c, k, n), parts[4] = {0};
    for (int i = 0; i < n; i++)
        parts[i] = const_scalar(c, k, bits[i]);
    for (size_t i = 0; i < c->num_comps; i++) {
        if (c->comps[i].type == type && !memcmp(c->comps[i].parts, parts, sizeof(parts)))
            return c->comps[i].id;
    }
    struct composite *list = (struct composite *)realloc(c->comps, (c->num_comps + 1) * sizeof(*list));
    if (!list)
        die(c, "out of memory");
    c->comps = list;
    struct composite *e = &list[c->num_comps++];
    e->type = type;
    memcpy(e->parts, parts, sizeof(parts));
    e->id = c->next_id++;
    uint32_t args[6] = {type, e->id, parts[0], parts[1], parts[2], parts[3]};
    emit_list(c, &c->types, SpvConstantComposite, 2 + n, args);
    return e->id;
}

static uint32_t const_splat(struct conv *c, enum kind k, int n, uint32_t bits)
{
    const uint32_t v[4] = {bits, bits, bits, bits};
    return const_vec(c, k, n, v);
}

static uint32_t pointer(struct conv *c, uint32_t cls, uint32_t type)
{
    uint32_t id = c->next_id++;
    EMIT(&c->types, SpvTypePointer, id, cls, type);
    return id;
}

static uint32_t array_type(struct conv *c, uint32_t elem, uint32_t n)
{
    uint32_t len = const_scalar(c, K_UINT, n), id = c->next_id++;
    EMIT(&c->types, SpvTypeArray, id, elem, len);
    return id;
}

/* ---- code helpers: result = op(args) ---- */
static uint32_t op1(struct conv *c, int op, uint32_t type, uint32_t a)
{
    uint32_t id = c->next_id++;
    EMIT(&c->code, op, type, id, a);
    return id;
}

static uint32_t op2(struct conv *c, int op, uint32_t type, uint32_t a, uint32_t b)
{
    uint32_t id = c->next_id++;
    EMIT(&c->code, op, type, id, a, b);
    return id;
}

static uint32_t op3(struct conv *c, int op, uint32_t type, uint32_t a, uint32_t b, uint32_t d)
{
    uint32_t id = c->next_id++;
    EMIT(&c->code, op, type, id, a, b, d);
    return id;
}

static uint32_t ext(struct conv *c, int fn, uint32_t type, int n, uint32_t a, uint32_t b, uint32_t d)
{
    uint32_t id = c->next_id++;
    uint32_t args[7] = {type, id, c->glsl, (uint32_t)fn, a, b, d};
    emit_list(c, &c->code, SpvExtInst, 4 + n, args);
    return id;
}

static uint32_t cast(struct conv *c, uint32_t v, enum kind from, enum kind to, int n)
{
    return from == to ? v : op1(c, SpvBitcast, vec_type(c, to, n), v);
}

static uint32_t shuffle(struct conv *c, uint32_t v, enum kind k, int n, const uint8_t *sel)
{
    uint32_t type = vec_type(c, k, n), id;
    if (n == 4 && sel[0] == 0 && sel[1] == 1 && sel[2] == 2 && sel[3] == 3)
        return v;
    id = c->next_id++;
    if (n == 1) {
        EMIT(&c->code, SpvCompositeExtract, type, id, v, sel[0]);
        return id;
    }
    uint32_t args[8] = {type, id, v, v};
    for (int i = 0; i < n; i++)
        args[4 + i] = sel[i];
    emit_list(c, &c->code, SpvVectorShuffle, 4 + n, args);
    return id;
}

static uint32_t construct(struct conv *c, enum kind k, int n, const uint32_t *parts)
{
    if (n == 1)
        return parts[0];
    uint32_t args[6] = {vec_type(c, k, n), c->next_id++};
    for (int i = 0; i < n; i++)
        args[2 + i] = parts[i];
    emit_list(c, &c->code, SpvCompositeConstruct, 2 + n, args);
    return args[1];
}

static void label(struct conv *c, uint32_t id)
{
    EMIT(&c->code, SpvLabel, id);
}

/* ---- operands ---- */
static uint32_t next(struct conv *c)
{
    if (c->tok >= c->end)
        die(c, "truncated shader");
    return *c->tok++;
}

static void read_operand(struct conv *c, struct operand *o)
{
    memset(o, 0, sizeof(*o));
    uint32_t t = next(c);
    o->type = t >> 12 & 0xff;
    o->dims = t >> 20 & 3;
    if ((t & 3) == 3)
        die(c, "unsupported operand size");
    o->comps = (t & 3) == 2 ? 4 : t & 3;
    o->mask = 1;
    if (o->comps == 4) {
        int mode = t >> 2 & 3;                  /* 0 write mask, 1 swizzle, 2 one component */
        o->mask = mode == 0 ? t >> 4 & 15 : 15;
        for (int i = 0; i < 4; i++)
            o->swz[i] = (uint8_t)(mode == 0 ? i : mode == 1 ? t >> (4 + 2 * i) & 3 : t >> 4 & 3);
    }
    for (uint32_t e = t; e >> 31;) {
        e = next(c);
        if ((e & 63) == 1) {
            o->neg = e >> 6 & 1;
            o->abs = e >> 7 & 1;
        }
    }
    if (o->type == OPERAND_IMM32) {
        for (int i = 0; i < (o->comps == 4 ? 4 : 1); i++)
            o->imm[i] = next(c);
    }
    for (int i = 0; i < o->dims; i++) {
        int repr = t >> (22 + 3 * i) & 7;       /* 0 number, 2 register, 3 number + register */
        if (repr == 0 || repr == 3)
            o->index[i] = next(c);
        if (repr == 2 || repr == 3) {
            struct operand r;
            read_operand(c, &r);
            if (i != o->dims - 1 || r.type != OPERAND_TEMP)
                die(c, "unsupported relative index");
            o->rel = true;
            o->rel_reg = r.index[0];
            o->rel_comp = r.swz[0];
        } else if (repr != 0) {
            die(c, "unsupported index form");
        }
    }
}

static uint32_t temp_var(struct conv *c, uint32_t r)
{
    if (r >= (uint32_t)c->num_temps)
        die(c, "temp register out of range");
    return c->temps[r];
}

/* A float constant that is really an integer must not pass through code that
 * could flush or canonicalise it. */
static bool odd_float(uint32_t bits)
{
    uint32_t e = bits & 0x7f800000;
    return e == 0x7f800000 || (e == 0 && (bits & 0x7fffff));
}

/* Load n components; result component i is operand component pick[i]. */
static uint32_t load_n(struct conv *c, const struct operand *o, enum kind want, int n, const uint8_t *pick)
{
    uint8_t sel[4] = {0};
    uint32_t v = 0;
    enum kind have = K_FLOAT;
    for (int i = 0; i < n; i++)
        sel[i] = o->comps == 4 ? o->swz[pick[i]] : 0;

    switch (o->type) {
    case OPERAND_IMM32: {
        uint32_t bits[4];
        bool odd = false;
        for (int i = 0; i < n; i++) {
            bits[i] = o->imm[o->comps == 4 ? pick[i] : 0];
            odd |= odd_float(bits[i]);
        }
        have = want == K_FLOAT && odd ? K_UINT : want;
        v = const_vec(c, have, n, bits);
        break;
    }
    case OPERAND_TEMP:
        v = op1(c, SpvLoad, vec_type(c, K_FLOAT, 4), temp_var(c, o->index[0]));
        v = shuffle(c, v, have, n, sel);
        break;
    case OPERAND_THREAD_ID:
    case OPERAND_ID_IN_GROUP:
    case OPERAND_GROUP_ID: {
        uint32_t var = o->type == OPERAND_THREAD_ID ? c->in_thread :
                       o->type == OPERAND_ID_IN_GROUP ? c->in_local : c->in_group;
        for (int i = 0; i < n; i++)
            sel[i] = sel[i] > 2 ? 2 : sel[i];
        have = K_UINT;
        v = op1(c, SpvLoad, vec_type(c, K_UINT, 3), var);
        if (n < 4 && !(n == 3 && sel[0] == 0 && sel[1] == 1 && sel[2] == 2))
            v = shuffle(c, v, have, n, sel);
        else if (n == 4) {
            uint32_t args[8] = {vec_type(c, have, 4), c->next_id++, v, v, sel[0], sel[1], sel[2], sel[3]};
            emit_list(c, &c->code, SpvVectorShuffle, 8, args);
            v = args[1];
        }
        break;
    }
    case OPERAND_CBUFFER:
    case OPERAND_ICB: {
        bool is_cb = o->type == OPERAND_CBUFFER;
        uint32_t base = !is_cb ? c->icb : o->index[0] < 4 ? c->cb[o->index[0]] : 0;
        uint32_t row = const_scalar(c, K_UINT, o->index[is_cb ? 1 : 0]), parts[4];
        if (!base)
            die(c, "undeclared constant buffer");
        if (o->rel) {
            uint8_t rc = (uint8_t)o->rel_comp;
            uint32_t r = op1(c, SpvLoad, vec_type(c, K_FLOAT, 4), temp_var(c, o->rel_reg));
            r = cast(c, shuffle(c, r, K_FLOAT, 1, &rc), K_FLOAT, K_UINT, 1);
            row = op2(c, SpvIAdd, vec_type(c, K_UINT, 1), row, r);
        }
        for (int i = 0; i < n; i++) {
            uint32_t p = c->next_id++, comp = const_scalar(c, K_UINT, sel[i]);
            if (is_cb)
                EMIT(&c->code, SpvAccessChain, c->ptr_cb_comp, p, base, const_scalar(c, K_UINT, 0), row, comp);
            else
                EMIT(&c->code, SpvAccessChain, c->ptr_icb_comp, p, base, row, comp);
            parts[i] = op1(c, SpvLoad, vec_type(c, K_UINT, 1), p);
        }
        have = K_UINT;
        v = construct(c, have, n, parts);
        break;
    }
    default:
        die(c, "unsupported source operand %d", o->type);
    }

    if (o->abs || o->neg) {
        enum kind k = want == K_FLOAT ? K_FLOAT : K_INT;
        uint32_t type = vec_type(c, k, n);
        v = cast(c, v, have, k, n);
        have = k;
        if (o->abs) {
            if (k != K_FLOAT)
                die(c, "absolute value of an integer");
            v = ext(c, GlslFAbs, type, 1, v, 0, 0);
        }
        if (o->neg)
            v = op1(c, k == K_FLOAT ? SpvFNegate : SpvSNegate, type, v);
    }
    return cast(c, v, have, want, n);
}

static int mask_list(uint8_t mask, uint8_t *pick)
{
    int n = 0;
    for (int i = 0; i < 4; i++) {
        if (mask >> i & 1)
            pick[n++] = (uint8_t)i;
    }
    return n;
}

static void store(struct conv *c, const struct operand *d, uint32_t v, enum kind k, bool sat)
{
    uint8_t pick[4];
    int n = mask_list(d->mask, pick);
    if (d->type == OPERAND_NULL)
        return;
    if (d->type != OPERAND_TEMP || !n)
        die(c, "unsupported destination operand %d", d->type);
    uint32_t f4 = vec_type(c, K_FLOAT, 4), var = temp_var(c, d->index[0]);
    v = cast(c, v, k, K_FLOAT, n);
    if (sat) {
        uint32_t lo = const_splat(c, K_FLOAT, n, 0), hi = const_splat(c, K_FLOAT, n, 0x3f800000);
        v = ext(c, GlslFClamp, vec_type(c, K_FLOAT, n), 3, v, lo, hi);
    }
    if (n == 1) {
        uint32_t p = c->next_id++;
        EMIT(&c->code, SpvAccessChain, c->ptr_temp_comp, p, var, const_scalar(c, K_UINT, pick[0]));
        var = p;
    } else if (n < 4) {
        uint32_t old = op1(c, SpvLoad, f4, var);
        uint32_t args[8] = {f4, c->next_id++, old, v, 0, 1, 2, 3};
        for (int i = 0; i < n; i++)
            args[4 + pick[i]] = (uint32_t)(4 + i);
        emit_list(c, &c->code, SpvVectorShuffle, 8, args);
        v = args[1];
    }
    EMIT(&c->code, SpvStore, var, v);
}

/* Direct3D comparisons yield all bits set or none. */
static uint32_t to_mask(struct conv *c, uint32_t b, int n)
{
    uint32_t yes = const_splat(c, K_UINT, n, 0xffffffffu), no = const_splat(c, K_UINT, n, 0);
    return op3(c, SpvSelect, vec_type(c, K_UINT, n), b, yes, no);
}

/* ---- declarations ---- */
static uint32_t resource_var(struct conv *c, uint32_t type, uint32_t cls, uint32_t binding, const char *name)
{
    uint32_t ptr = pointer(c, cls, type), id = c->next_id++;
    EMIT(&c->types, SpvVariable, ptr, id, cls);
    EMIT(&c->deco, SpvDecorate, id, DecoDescriptorSet, 0);
    EMIT(&c->deco, SpvDecorate, id, DecoBinding, binding);
    set_name(c, id, name);
    return id;
}

static uint32_t input_var(struct conv *c, uint32_t builtin)
{
    uint32_t id = c->next_id++;
    EMIT(&c->types, SpvVariable, c->ptr_input, id, ClassInput);
    EMIT(&c->deco, SpvDecorate, id, DecoBuiltIn, builtin);
    return id;
}

static void declare_icb(struct conv *c, const uint32_t *d, uint32_t count)
{
    uint32_t rows = count / 4, ids[64], arr, init, ptr;
    if (!rows || rows > 64 || c->icb)
        die(c, "unsupported constant table");
    arr = array_type(c, vec_type(c, K_UINT, 4), rows);
    for (uint32_t i = 0; i < rows; i++)
        ids[i] = const_vec(c, K_UINT, 4, d + 4 * i);
    init = c->next_id++;
    put(c, &c->types, (3 + rows) << 16 | SpvConstantComposite);
    put(c, &c->types, arr);
    put(c, &c->types, init);
    for (uint32_t i = 0; i < rows; i++)
        put(c, &c->types, ids[i]);
    ptr = pointer(c, ClassPrivate, arr);
    c->icb = c->next_id++;
    EMIT(&c->types, SpvVariable, ptr, c->icb, ClassPrivate, init);
    c->ptr_icb_comp = pointer(c, ClassPrivate, vec_type(c, K_UINT, 1));
}

static void declaration(struct conv *c, int op, uint32_t t0)
{
    struct operand o;
    char name[16];
    switch (op) {
    case OP_DCL_FLAGS:
    case OP_DCL_INPUT:                          /* the three inputs always exist */
        return;
    case OP_DCL_TEMPS:
        c->num_temps = (int)next(c);
        if (c->num_temps < 0 || c->num_temps > 64)
            die(c, "too many temp registers");
        return;
    case OP_DCL_GROUP:
        for (int i = 0; i < 3; i++)
            c->info.group[i] = next(c);
        return;
    case OP_DCL_CBUFFER: {
        read_operand(c, &o);
        uint32_t slot = o.index[0], rows = o.index[1];
        if (slot >= 4 || !rows || rows > 4096)
            die(c, "unsupported constant buffer");
        uint32_t arr = array_type(c, vec_type(c, K_UINT, 4), rows), block = c->next_id++;
        EMIT(&c->types, SpvTypeStruct, block, arr);
        EMIT(&c->deco, SpvDecorate, arr, DecoArrayStride, 16);
        EMIT(&c->deco, SpvDecorate, block, DecoBlock);
        EMIT(&c->deco, SpvMemberDecorate, block, 0, DecoOffset, 0);
        c->cb[slot] = resource_var(c, block, ClassUniform, LSFG_DXBC_BINDING_CBUFFER + slot, "CB");
        if (!c->ptr_cb_comp)
            c->ptr_cb_comp = pointer(c, ClassUniform, vec_type(c, K_UINT, 1));
        if (c->info.cbuffers <= (int)slot)
            c->info.cbuffers = (int)slot + 1;
        return;
    }
    case OP_DCL_SAMPLER: {
        read_operand(c, &o);
        uint32_t slot = o.index[0];
        if (slot >= 4)
            die(c, "unsupported sampler slot");
        snprintf(name, sizeof(name), slot ? "Sampler%u" : "Sampler", (unsigned)slot);
        c->smp[slot] = resource_var(c, c->t_sampler, ClassUniformConstant, LSFG_DXBC_BINDING_SAMPLER + slot, name);
        if (c->info.samplers <= (int)slot)
            c->info.samplers = (int)slot + 1;
        return;
    }
    case OP_DCL_RESOURCE:
    case OP_DCL_UAV: {
        if ((t0 >> 11 & 31) != 3)
            die(c, "only 2D textures are supported");
        read_operand(c, &o);
        uint32_t slot = o.index[0];
        if (slot >= 16)
            die(c, "unsupported texture slot");
        if (op == OP_DCL_RESOURCE) {
            snprintf(name, sizeof(name), "Input%u", (unsigned)slot + 1);
            c->tex[slot] = resource_var(c, c->t_texture, ClassUniformConstant, LSFG_DXBC_BINDING_TEXTURE + slot, name);
            if (c->info.textures <= (int)slot)
                c->info.textures = (int)slot + 1;
            return;
        }
        if (c->info.images <= (int)slot)
            c->info.images = (int)slot + 1;
        if (c->drop >> slot & 1)
            return;
        snprintf(name, sizeof(name), "Output%u", (unsigned)slot + 1);
        c->img[slot] = resource_var(c, c->t_image, ClassUniformConstant, LSFG_DXBC_BINDING_IMAGE + slot, name);
        EMIT(&c->deco, SpvDecorate, c->img[slot], DecoNonReadable);
        return;
    }
    case OP_DCL_TGSM: {
        read_operand(c, &o);
        uint32_t slot = o.index[0], stride = next(c), count = next(c);
        if (slot >= 2 || stride % 4 || !stride || !count || stride > 65536 || count > 65536)
            die(c, "unsupported shared memory");
        uint32_t arr = array_type(c, vec_type(c, K_FLOAT, 1), stride / 4 * count);
        uint32_t ptr = pointer(c, ClassWorkgroup, arr);
        c->shared_stride[slot] = stride;
        c->shared[slot] = c->next_id++;
        EMIT(&c->types, SpvVariable, ptr, c->shared[slot], ClassWorkgroup);
        if (!c->ptr_shared)
            c->ptr_shared = pointer(c, ClassWorkgroup, vec_type(c, K_FLOAT, 1));
        return;
    }
    default:
        die(c, "unsupported shader declaration %d", op);
    }
}

/* ---- instructions ---- */
static const uint8_t first4[4] = {0, 1, 2, 3};
static const uint8_t only_w[1] = {3};

static uint32_t load_texture(struct conv *c, const struct operand *t)
{
    if (t->type != OPERAND_RESOURCE || t->index[0] >= 16 || !c->tex[t->index[0]])
        die(c, "undeclared texture");
    return op1(c, SpvLoad, c->t_texture, c->tex[t->index[0]]);
}

static void read_texture(struct conv *c, int op, const struct operand *o, const int *off)
{
    const struct operand *d = &o[0], *uv = &o[1], *t = &o[2];
    uint32_t tex = load_texture(c, t), pos, lod, src = tex, coff = 0;
    int spv = SpvImageFetch;
    if (op == OP_LD) {
        pos = load_n(c, uv, K_INT, 2, first4);
        lod = load_n(c, uv, K_INT, 1, only_w);
    } else {
        const struct operand *s = &o[3];
        if (s->type != OPERAND_SAMPLER || s->index[0] >= 4 || !c->smp[s->index[0]])
            die(c, "undeclared sampler");
        pos = load_n(c, uv, K_FLOAT, 2, first4);
        lod = load_n(c, &o[4], K_FLOAT, 1, first4);
        src = op2(c, SpvSampledImage, c->t_combined, tex, op1(c, SpvLoad, c->t_sampler, c->smp[s->index[0]]));
        spv = SpvImageSampleExplicitLod;
    }
    if (off) {
        const uint32_t bits[2] = {(uint32_t)off[0], (uint32_t)off[1]};
        coff = const_vec(c, K_INT, 2, bits);
    }
    uint32_t args[7] = {vec_type(c, K_FLOAT, 4), c->next_id++, src, pos, off ? 2 | 8 : 2, lod, coff};
    emit_list(c, &c->code, spv, off ? 7 : 6, args);

    uint8_t pick[4], sel[4];
    int n = mask_list(d->mask, pick);
    for (int i = 0; i < n; i++)
        sel[i] = t->swz[pick[i]];
    store(c, d, shuffle(c, args[1], K_FLOAT, n, sel), K_FLOAT, false);
}

static uint32_t shared_slot(struct conv *c, const struct operand *g)
{
    if (g->type != OPERAND_TGSM || g->index[0] >= 2 || !c->shared[g->index[0]])
        die(c, "undeclared shared memory");
    return g->index[0];
}

/* Address of one float inside structure `idx`, at a byte offset plus comp. */
static uint32_t shared_ptr(struct conv *c, uint32_t slot, uint32_t idx, uint32_t byte, uint32_t comp)
{
    uint32_t u = vec_type(c, K_UINT, 1);
    uint32_t a = op2(c, SpvIMul, u, idx, const_scalar(c, K_UINT, c->shared_stride[slot] / 4));
    uint32_t b = op2(c, SpvShiftRightLogical, u, byte, const_scalar(c, K_UINT, 2));
    a = op2(c, SpvIAdd, u, op2(c, SpvIAdd, u, a, b), const_scalar(c, K_UINT, comp));
    return op2(c, SpvAccessChain, c->ptr_shared, c->shared[slot], a);
}

static void instruction(struct conv *c, int op, uint32_t t0, const uint32_t *stop)
{
    const bool sat = t0 >> 13 & 1;
    int off[2] = {0, 0}, no = 0;
    bool has_off = false;
    struct operand o[6];
    uint8_t pick[4];

    for (uint32_t e = t0; e >> 31;) {
        e = next(c);
        if ((e & 63) == 1) {                    /* texel offset, two signed 4-bit numbers */
            off[0] = (int)((e >> 9 & 15) ^ 8) - 8;
            off[1] = (int)((e >> 13 & 15) ^ 8) - 8;
            has_off = true;
        }
    }
    while (c->tok < stop) {
        if (no == 6)
            die(c, "too many operands for instruction %d", op);
        read_operand(c, &o[no++]);
    }
    int n = no ? mask_list(o[0].mask, pick) : 0;
    if (no && !n)
        die(c, "instruction %d writes nothing", op);

#define NEED(k) do { if (no != (k)) die(c, "instruction %d has %d operands", op, no); } while (0)
#define F(i) load_n(c, &o[i], K_FLOAT, n, pick)
#define I(i) load_n(c, &o[i], K_UINT, n, pick)
#define S(i) load_n(c, &o[i], K_INT, n, pick)
#define FT vec_type(c, K_FLOAT, n)
#define UT vec_type(c, K_UINT, n)
#define IT vec_type(c, K_INT, n)
#define BT vec_type(c, K_BOOL, n)

    uint32_t a, b, d;
    switch (op) {
    case OP_NOP:
        return;
    case OP_MOV:
        NEED(2);
        store(c, &o[0], F(1), K_FLOAT, sat);
        return;
    case OP_ADD: case OP_MUL: case OP_DIV:
        NEED(3);
        a = F(1);
        b = F(2);
        store(c, &o[0], op2(c, op == OP_ADD ? SpvFAdd : op == OP_MUL ? SpvFMul : SpvFDiv, FT, a, b), K_FLOAT, sat);
        return;
    case OP_MAD:
        NEED(4);
        a = F(1);
        b = F(2);
        d = F(3);
        store(c, &o[0], op2(c, SpvFAdd, FT, op2(c, SpvFMul, FT, a, b), d), K_FLOAT, sat);
        return;
    case OP_MIN: case OP_MAX:
        NEED(3);
        a = F(1);
        b = F(2);
        store(c, &o[0], ext(c, op == OP_MIN ? GlslFMin : GlslFMax, FT, 2, a, b, 0), K_FLOAT, sat);
        return;
    case OP_EXP: case OP_LOG: case OP_SQRT: case OP_RSQ: case OP_FRC:
    case OP_ROUND_NE: case OP_ROUND_NI: case OP_ROUND_PI: case OP_ROUND_Z: {
        int fn = op == OP_EXP ? GlslExp2 : op == OP_LOG ? GlslLog2 : op == OP_SQRT ? GlslSqrt :
                 op == OP_RSQ ? GlslInverseSqrt : op == OP_FRC ? GlslFract :
                 op == OP_ROUND_NE ? GlslRoundEven : op == OP_ROUND_NI ? GlslFloor :
                 op == OP_ROUND_PI ? GlslCeil : GlslTrunc;
        NEED(2);
        store(c, &o[0], ext(c, fn, FT, 1, F(1), 0, 0), K_FLOAT, sat);
        return;
    }
    case OP_DP2: case OP_DP3: case OP_DP4: {
        int k = op - OP_DP2 + 2;
        NEED(3);
        a = load_n(c, &o[1], K_FLOAT, k, first4);
        b = load_n(c, &o[2], K_FLOAT, k, first4);
        a = op2(c, SpvDot, vec_type(c, K_FLOAT, 1), a, b);
        const uint32_t parts[4] = {a, a, a, a};
        store(c, &o[0], construct(c, K_FLOAT, n, parts), K_FLOAT, sat);
        return;
    }
    case OP_GE: case OP_LT: case OP_EQ: case OP_NE:
        NEED(3);
        a = F(1);
        b = F(2);
        d = op2(c, op == OP_GE ? SpvFOrdGreaterThanEqual : op == OP_LT ? SpvFOrdLessThan :
                   op == OP_EQ ? SpvFOrdEqual : SpvFUnordNotEqual, BT, a, b);
        store(c, &o[0], to_mask(c, d, n), K_UINT, false);
        return;
    case OP_IEQ: case OP_INE: case OP_ULT: case OP_UGE:
        NEED(3);
        a = I(1);
        b = I(2);
        d = op2(c, op == OP_IEQ ? SpvIEqual : op == OP_INE ? SpvINotEqual :
                   op == OP_ULT ? SpvULessThan : SpvUGreaterThanEqual, BT, a, b);
        store(c, &o[0], to_mask(c, d, n), K_UINT, false);
        return;
    case OP_ILT: case OP_IGE:
        NEED(3);
        a = S(1);
        b = S(2);
        d = op2(c, op == OP_ILT ? SpvSLessThan : SpvSGreaterThanEqual, BT, a, b);
        store(c, &o[0], to_mask(c, d, n), K_UINT, false);
        return;
    case OP_AND: case OP_OR: case OP_XOR: case OP_IADD:
        NEED(3);
        a = I(1);
        b = I(2);
        store(c, &o[0], op2(c, op == OP_AND ? SpvBitwiseAnd : op == OP_OR ? SpvBitwiseOr :
                               op == OP_XOR ? SpvBitwiseXor : SpvIAdd, UT, a, b), K_UINT, false);
        return;
    case OP_ISHL: case OP_USHR: case OP_ISHR:
        NEED(3);
        a = op == OP_ISHR ? S(1) : I(1);
        b = op2(c, SpvBitwiseAnd, UT, I(2), const_splat(c, K_UINT, n, 31));
        if (op == OP_ISHR)
            store(c, &o[0], op2(c, SpvShiftRightArithmetic, IT, a, b), K_INT, false);
        else
            store(c, &o[0], op2(c, op == OP_ISHL ? SpvShiftLeftLogical : SpvShiftRightLogical, UT, a, b), K_UINT, false);
        return;
    case OP_NOT:
        NEED(2);
        store(c, &o[0], op1(c, SpvNot, UT, I(1)), K_UINT, false);
        return;
    case OP_INEG:
        NEED(2);
        store(c, &o[0], op1(c, SpvSNegate, IT, S(1)), K_INT, false);
        return;
    case OP_IMAX: case OP_IMIN:
        NEED(3);
        a = S(1);
        b = S(2);
        store(c, &o[0], ext(c, op == OP_IMAX ? GlslSMax : GlslSMin, IT, 2, a, b, 0), K_INT, false);
        return;
    case OP_UMAX: case OP_UMIN:
        NEED(3);
        a = I(1);
        b = I(2);
        store(c, &o[0], ext(c, op == OP_UMAX ? GlslUMax : GlslUMin, UT, 2, a, b, 0), K_UINT, false);
        return;
    case OP_IMUL:                               /* high half, low half, a, b */
        NEED(4);
        if (o[0].type != OPERAND_NULL)
            die(c, "64-bit multiply");
        n = mask_list(o[1].mask, pick);
        a = I(2);
        b = I(3);
        store(c, &o[1], op2(c, SpvIMul, UT, a, b), K_UINT, false);
        return;
    case OP_IMAD:
        NEED(4);
        a = I(1);
        b = I(2);
        d = I(3);
        store(c, &o[0], op2(c, SpvIAdd, UT, op2(c, SpvIMul, UT, a, b), d), K_UINT, false);
        return;
    case OP_UDIV: {                             /* quotient, remainder, a, b */
        uint32_t r[2] = {0, 0};
        NEED(4);
        for (int i = 0; i < 2; i++) {           /* read everything before writing */
            if (o[i].type == OPERAND_NULL)
                continue;
            n = mask_list(o[i].mask, pick);
            a = I(2);
            b = I(3);
            r[i] = op2(c, i ? SpvUMod : SpvUDiv, UT, a, b);
        }
        for (int i = 0; i < 2; i++) {
            if (r[i])
                store(c, &o[i], r[i], K_UINT, false);
        }
        return;
    }
    case OP_UTOF:
        NEED(2);
        store(c, &o[0], op1(c, SpvConvertUToF, FT, I(1)), K_FLOAT, sat);
        return;
    case OP_ITOF:
        NEED(2);
        store(c, &o[0], op1(c, SpvConvertSToF, FT, S(1)), K_FLOAT, sat);
        return;
    case OP_FTOU:                               /* negative input gives 0 */
        NEED(2);
        a = F(1);
        a = ext(c, GlslFMax, FT, 2, a, const_splat(c, K_FLOAT, n, 0), 0);
        store(c, &o[0], op1(c, SpvConvertFToU, UT, a), K_UINT, false);
        return;
    case OP_FTOI:
        NEED(2);
        store(c, &o[0], op1(c, SpvConvertFToS, IT, F(1)), K_INT, false);
        return;
    case OP_MOVC:
        NEED(4);
        d = op2(c, SpvINotEqual, BT, I(1), const_splat(c, K_UINT, n, 0));
        a = F(2);
        b = F(3);
        store(c, &o[0], op3(c, SpvSelect, FT, d, a, b), K_FLOAT, sat);
        return;
    case OP_UBFE: case OP_BFI: {                /* width, offset, value[, base]; SPIR-V wants scalars */
        uint32_t parts[4], u1 = vec_type(c, K_UINT, 1), m31 = const_scalar(c, K_UINT, 31);
        NEED(op == OP_UBFE ? 4 : 5);
        for (int i = 0; i < n; i++) {
            uint32_t w = op2(c, SpvBitwiseAnd, u1, load_n(c, &o[1], K_UINT, 1, &pick[i]), m31);
            uint32_t s = op2(c, SpvBitwiseAnd, u1, load_n(c, &o[2], K_UINT, 1, &pick[i]), m31);
            a = load_n(c, &o[3], K_UINT, 1, &pick[i]);
            if (op == OP_UBFE) {
                parts[i] = op3(c, SpvBitFieldUExtract, u1, a, s, w);
            } else {
                b = load_n(c, &o[4], K_UINT, 1, &pick[i]);
                parts[i] = c->next_id++;
                EMIT(&c->code, SpvBitFieldInsert, u1, parts[i], b, a, s, w);
            }
        }
        store(c, &o[0], construct(c, K_UINT, n, parts), K_UINT, false);
        return;
    }
    case OP_RESINFO: {
        int ret = t0 >> 11 & 3;                 /* 0 float, 2 unsigned */
        enum kind k = ret == 2 ? K_INT : K_FLOAT;
        uint32_t parts[4];
        NEED(3);
        if (ret == 1)
            die(c, "unsupported size query");
        if (o[2].type == OPERAND_UAV) {         /* size of an output image */
            uint32_t slot = o[2].index[0];
            if (slot >= 16 || !c->img[slot])
                die(c, "undeclared image");
            a = op1(c, SpvLoad, c->t_image, c->img[slot]);
            a = op1(c, SpvImageQuerySize, vec_type(c, K_INT, 2), a);
        } else {
            a = load_texture(c, &o[2]);
            b = load_n(c, &o[1], K_INT, 1, first4);
            a = op2(c, SpvImageQuerySizeLod, vec_type(c, K_INT, 2), a, b);
        }
        if (k == K_FLOAT)
            a = op1(c, SpvConvertSToF, vec_type(c, K_FLOAT, 2), a);
        for (int i = 0; i < n; i++) {
            uint8_t s = o[2].swz[pick[i]];
            if (s > 1)
                die(c, "size query reads more than width and height");
            parts[i] = shuffle(c, a, k, 1, &s);
        }
        store(c, &o[0], construct(c, k, n, parts), k, false);
        return;
    }
    case OP_LD:
        NEED(3);
        read_texture(c, op, o, has_off ? off : NULL);
        return;
    case OP_SAMPLE_L:
        NEED(5);
        read_texture(c, op, o, has_off ? off : NULL);
        return;
    case OP_STORE_UAV: {
        NEED(3);
        uint32_t slot = o[0].index[0];
        if (o[0].type != OPERAND_UAV || slot >= 16)
            die(c, "unsupported image");
        if (c->drop >> slot & 1)
            return;
        if (!c->img[slot])
            die(c, "undeclared image");
        a = load_n(c, &o[1], K_INT, 2, first4);
        b = load_n(c, &o[2], K_FLOAT, 4, first4);
        d = op1(c, SpvLoad, c->t_image, c->img[slot]);
        EMIT(&c->code, SpvImageWrite, d, a, b);
        return;
    }
    case OP_LD_STRUCT: {
        uint32_t parts[4], slot;
        NEED(4);
        slot = shared_slot(c, &o[3]);
        a = load_n(c, &o[1], K_UINT, 1, first4);
        b = load_n(c, &o[2], K_UINT, 1, first4);
        for (int i = 0; i < n; i++)
            parts[i] = op1(c, SpvLoad, vec_type(c, K_FLOAT, 1), shared_ptr(c, slot, a, b, o[3].swz[pick[i]]));
        store(c, &o[0], construct(c, K_FLOAT, n, parts), K_FLOAT, false);
        return;
    }
    case OP_STORE_STRUCT: {
        NEED(4);
        uint32_t slot = shared_slot(c, &o[0]);
        a = load_n(c, &o[1], K_UINT, 1, first4);
        b = load_n(c, &o[2], K_UINT, 1, first4);
        for (int i = 0; i < n; i++) {
            uint32_t v = load_n(c, &o[3], K_FLOAT, 1, &pick[i]), p = shared_ptr(c, slot, a, b, pick[i]);
            EMIT(&c->code, SpvStore, p, v);
        }
        return;
    }
    case OP_SYNC:                               /* group memory + all threads of the group */
        if ((t0 >> 11 & 15) != 3)
            die(c, "unsupported barrier");
        a = const_scalar(c, K_UINT, 2);         /* Workgroup scope */
        b = const_scalar(c, K_UINT, 0x108);     /* AcquireRelease | WorkgroupMemory */
        EMIT(&c->code, SpvControlBarrier, a, a, b);
        return;
    case OP_IF: {
        NEED(1);
        if (c->num_ifs == 16)
            die(c, "nesting too deep");
        uint32_t then = c->next_id++, zero = const_scalar(c, K_UINT, 0);
        a = load_n(c, &o[0], K_UINT, 1, first4);
        b = op2(c, t0 >> 18 & 1 ? SpvINotEqual : SpvIEqual, vec_type(c, K_BOOL, 1), a, zero);
        c->ifs[c->num_ifs].other = c->next_id++;
        c->ifs[c->num_ifs].merge = c->next_id++;
        c->ifs[c->num_ifs].has_else = false;
        EMIT(&c->code, SpvSelectionMerge, c->ifs[c->num_ifs].merge, 0);
        EMIT(&c->code, SpvBranchConditional, b, then, c->ifs[c->num_ifs].other);
        label(c, then);
        c->num_ifs++;
        return;
    }
    case OP_ELSE:
        if (!c->num_ifs || c->ifs[c->num_ifs - 1].has_else)
            die(c, "stray else");
        EMIT(&c->code, SpvBranch, c->ifs[c->num_ifs - 1].merge);
        label(c, c->ifs[c->num_ifs - 1].other);
        c->ifs[c->num_ifs - 1].has_else = true;
        return;
    case OP_ENDIF:
        if (!c->num_ifs)
            die(c, "stray endif");
        c->num_ifs--;
        EMIT(&c->code, SpvBranch, c->ifs[c->num_ifs].merge);
        if (!c->ifs[c->num_ifs].has_else) {
            label(c, c->ifs[c->num_ifs].other);
            EMIT(&c->code, SpvBranch, c->ifs[c->num_ifs].merge);
        }
        label(c, c->ifs[c->num_ifs].merge);
        return;
    case OP_RET:
        if (c->num_ifs)
            die(c, "early return");
        emit_list(c, &c->code, SpvReturn, 0, NULL);
        c->returned = true;
        return;
    default:
        die(c, "unsupported shader instruction %d", op);
    }
#undef NEED
#undef F
#undef I
#undef S
#undef FT
#undef UT
#undef IT
#undef BT
}

static uint32_t rd32(const uint8_t *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

bool lsfg_dxbc_is(const void *data, size_t size)
{
    return data && size >= 32 && !memcmp(data, "DXBC", 4);
}

static void find_code(struct conv *c, const uint8_t *d, size_t size)
{
    if (!lsfg_dxbc_is(d, size))
        die(c, "not a Direct3D shader");
    uint32_t chunks = rd32(d + 28);
    if (chunks > 64 || size < 32 + (size_t)chunks * 4)
        die(c, "damaged shader file");
    for (uint32_t i = 0; i < chunks; i++) {
        size_t at = rd32(d + 32 + 4 * i);
        if (at > size || size - at < 16)
            die(c, "damaged shader file");
        if (memcmp(d + at, "SHEX", 4) && memcmp(d + at, "SHDR", 4))
            continue;
        uint32_t count = rd32(d + at + 4) / 4;
        if (count < 2 || count > (size - at - 8) / 4)
            die(c, "damaged shader code");
        c->tokens = (uint32_t *)malloc(count * sizeof(*c->tokens));
        if (!c->tokens)
            die(c, "out of memory");
        for (uint32_t k = 0; k < count; k++)
            c->tokens[k] = rd32(d + at + 8 + 4 * (size_t)k);
        if (c->tokens[0] >> 16 != 5)
            die(c, "not a compute shader");
        if (c->tokens[1] < 2 || c->tokens[1] > count)
            die(c, "damaged shader code");
        c->tok = c->tokens + 2;
        c->end = c->tokens + c->tokens[1];
        return;
    }
    die(c, "no shader code");
}

static void append(struct conv *c, const struct words *in)
{
    for (size_t i = 0; i < in->n; i++)
        put(c, &c->out, in->d[i]);
}

static void convert(struct conv *c, const uint8_t *data, size_t size)
{
    find_code(c, data, size);

    c->glsl = c->next_id++;
    c->main_id = c->next_id++;
    c->t_void = c->next_id++;
    EMIT(&c->types, SpvTypeVoid, c->t_void);
    c->t_fn = c->next_id++;
    EMIT(&c->types, SpvTypeFunction, c->t_fn, c->t_void);
    uint32_t f1 = vec_type(c, K_FLOAT, 1), f4 = vec_type(c, K_FLOAT, 4);
    c->t_texture = c->next_id++;                /* 2D, sampled */
    EMIT(&c->types, SpvTypeImage, c->t_texture, f1, 1, 0, 0, 0, 1, 0);
    c->t_image = c->next_id++;                  /* 2D, storage, format taken from the view */
    EMIT(&c->types, SpvTypeImage, c->t_image, f1, 1, 0, 0, 0, 2, 0);
    c->t_sampler = c->next_id++;
    EMIT(&c->types, SpvTypeSampler, c->t_sampler);
    c->t_combined = c->next_id++;
    EMIT(&c->types, SpvTypeSampledImage, c->t_combined, c->t_texture);
    c->ptr_temp = pointer(c, ClassFunction, f4);
    c->ptr_temp_comp = pointer(c, ClassFunction, f1);
    c->ptr_input = pointer(c, ClassInput, vec_type(c, K_UINT, 3));
    c->in_thread = input_var(c, 28);            /* GlobalInvocationId */
    c->in_local = input_var(c, 27);             /* LocalInvocationId */
    c->in_group = input_var(c, 26);             /* WorkgroupId */

    while (c->tok < c->end && !c->returned) {
        const uint32_t *start = c->tok;
        uint32_t t0 = next(c);
        int op = t0 & 0x7ff;
        if (op == OP_CUSTOMDATA) {
            uint32_t len = next(c);
            if (len < 2 || len > (size_t)(c->end - start))
                die(c, "damaged constant data");
            if (t0 >> 11 == 3)
                declare_icb(c, c->tok, len - 2);
            c->tok = start + len;
            continue;
        }
        uint32_t len = t0 >> 24 & 0x7f;
        if (!len || len > (size_t)(c->end - start))
            die(c, "damaged instruction");
        if ((op >= OP_DCL_RESOURCE && op <= OP_DCL_FLAGS) || (op >= 143 && op <= 162)) {
            declaration(c, op, t0);
        } else {
            if (!c->in_body) {
                c->in_body = true;
                EMIT(&c->code, SpvFunction, c->t_void, c->main_id, 0, c->t_fn);
                label(c, c->next_id++);
                for (int i = 0; i < c->num_temps; i++) {
                    c->temps[i] = c->next_id++;
                    EMIT(&c->code, SpvVariable, c->ptr_temp, c->temps[i], ClassFunction);
                }
            }
            instruction(c, op, t0, start + len);
        }
        c->tok = start + len;
    }
    if (!c->returned)
        die(c, "shader has no end");
    emit_list(c, &c->code, SpvFunctionEnd, 0, NULL);

    struct words *out = &c->out;
    put(c, out, 0x07230203);
    put(c, out, 0x00010000);
    put(c, out, 0);
    put(c, out, c->next_id);
    put(c, out, 0);
    EMIT(out, SpvCapability, 1);                /* Shader */
    EMIT(out, SpvCapability, 50);               /* ImageQuery */
    EMIT(out, SpvCapability, 56);               /* StorageImageWriteWithoutFormat */
    put(c, out, (uint32_t)(2 + string_words("GLSL.std.450")) << 16 | SpvExtInstImport);
    put(c, out, c->glsl);
    put_string(c, out, "GLSL.std.450");
    EMIT(out, SpvMemoryModel, 0, 1);
    put(c, out, (uint32_t)(3 + string_words("main") + 3) << 16 | SpvEntryPoint);
    put(c, out, 5);                             /* GLCompute */
    put(c, out, c->main_id);
    put_string(c, out, "main");
    put(c, out, c->in_thread);
    put(c, out, c->in_local);
    put(c, out, c->in_group);
    EMIT(out, SpvExecutionMode, c->main_id, 17, c->info.group[0], c->info.group[1], c->info.group[2]);
    append(c, &c->names);
    append(c, &c->deco);
    append(c, &c->types);
    append(c, &c->code);
}

uint32_t *lsfg_dxbc_to_spirv(const void *data, size_t size, uint32_t drop_images,
                             size_t *num_words, struct lsfg_dxbc_info *info,
                             char *err, size_t err_size)
{
    uint32_t *result = NULL;
    struct conv *c = (struct conv *)calloc(1, sizeof(*c));
    if (err && err_size)
        err[0] = 0;
    if (!c)
        return NULL;
    c->err = err;
    c->err_size = err_size;
    c->drop = drop_images;
    c->next_id = 1;
    if (!setjmp(c->fail)) {
        convert(c, (const uint8_t *)data, size);
        if (info)
            *info = c->info;
        *num_words = c->out.n;
        c->out.n = 0;
    } else {
        free(c->out.d);
        c->out.d = NULL;
    }
    /* c itself never changes after setjmp, so reading through it is safe. */
    result = c->out.d;
    free(c->tokens);
    free(c->names.d);
    free(c->deco.d);
    free(c->types.d);
    free(c->code.d);
    free(c->consts);
    free(c->comps);
    free(c);
    return result;
}
