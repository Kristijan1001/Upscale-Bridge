//!HOOK MAIN
//!BIND HOOKED
//!BIND LUMA
//!DESC Upscale Bridge exact RGB atlas reconstruction v1
//!WIDTH HOOKED.w 2 /
//!HEIGHT HOOKED.h 2 /
//!COMPONENTS 3

// HEVC Main10 full-range Y contains three unmodified RGB10 planes:
// R at top left, G at top right, B at bottom left. UV is neutral.
// LUMA_mul applies only the decoder texture's integer packing normalization;
// it does not perform YUV range expansion or a YUV-to-RGB colour matrix.
// Integer texel fetches avoid bilinear mixing, including at quadrant seams.
// A floating-point FBO preserves all ten significant bits before display colour
// management. The stream has no display rotation or source crop.
highp float bridge_rgb10(highp float value) {
    return floor(clamp(value, 0.0, 1.0) * 1023.0 + 0.5) / 1023.0;
}

vec4 hook() {
    highp ivec2 logical = ivec2(LUMA_size) / 2;
    highp ivec2 p = ivec2(HOOKED_pos * vec2(logical));
    highp float r = bridge_rgb10(float(texelFetch(LUMA_raw, p, 0).r) * LUMA_mul);
    highp float g = bridge_rgb10(float(texelFetch(LUMA_raw, p + ivec2(logical.x, 0), 0).r) * LUMA_mul);
    highp float b = bridge_rgb10(float(texelFetch(LUMA_raw, p + ivec2(0, logical.y), 0).r) * LUMA_mul);
    return vec4(r, g, b, 1.0);
}
