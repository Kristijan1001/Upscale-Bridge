//!HOOK MAIN
//!BIND HOOKED
//!BIND LUMA
//!BIND CHROMA
//!DESC Upscale Bridge exact RGB plane reconstruction v2
//!WIDTH HOOKED.w 2 /
//!HEIGHT HOOKED.h
//!COMPONENTS 3

// Compact Main10 P010 transport. Y rows contain R | G. U contains the
// upper half of B, V the lower half. These are RGB code words, not YUV:
// read source planes directly without interpolation, range or matrix changes.
highp float bridge_rgb10_v2(highp float value) {
    return floor(clamp(value, 0.0, 1.0) * 1023.0 + 0.5) / 1023.0;
}

vec4 hook() {
    highp ivec2 logical = ivec2(int(LUMA_size.x) / 2, int(LUMA_size.y));
    highp ivec2 pixel = ivec2(HOOKED_pos * vec2(logical));
    highp float r = float(texelFetch(LUMA_raw, pixel, 0).r) * LUMA_mul;
    highp float g = float(texelFetch(LUMA_raw, pixel + ivec2(logical.x, 0), 0).r) * LUMA_mul;
    highp ivec2 bluePixel = ivec2(pixel.x, pixel.y % (logical.y / 2));
    highp vec2 blueHalves = vec2(texelFetch(CHROMA_raw, bluePixel, 0).rg) * CHROMA_mul;
    highp float b = pixel.y < logical.y / 2 ? blueHalves.r : blueHalves.g;
    return vec4(bridge_rgb10_v2(r), bridge_rgb10_v2(g), bridge_rgb10_v2(b), 1.0);
}
