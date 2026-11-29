// Input is the canonical, already quantized RGB10 render texture. OUTPUT is
// after libplacebo's color encoding, so its channels are the raw Y/Cb/Cr values.
// Put RGB codewords directly in Y; never apply an RGB-to-YUV matrix to them.
//!DESC Bridge preserve RGB10 source
//!HOOK RGB
//!BIND HOOKED
//!SAVE BRIDGE_RGB_SOURCE
//!COMPUTE 8 8 8 8

vec4 hook() {
    return texelFetch(HOOKED_raw, ivec2(HOOKED_pos * HOOKED_size), 0) * HOOKED_mul;
}

//!DESC Bridge exact RGB10 luma atlas
//!HOOK OUTPUT
//!BIND HOOKED
//!BIND BRIDGE_RGB_SOURCE
//!COMPUTE 8 8 8 8

vec4 hook() {
    ivec2 pixel = ivec2(HOOKED_pos * HOOKED_size);
    ivec2 size = ivec2(BRIDGE_RGB_SOURCE_size);
    ivec2 tile = pixel / size;
    ivec2 local = pixel % size;
    vec3 rgb = texelFetch(BRIDGE_RGB_SOURCE_raw, local, 0).rgb * BRIDGE_RGB_SOURCE_mul;
    float selected = tile.y == 0 ? (tile.x == 0 ? rgb.r : rgb.g)
                                : (tile.x == 0 ? rgb.b : 0.0);
    // Center each integer codeword's final P010 quantization bin. The bias is
    // removed by integer output quantization; it is not part of decoded RGB.
    // Exhaustive all-code proofs cover the final Vulkan/P010/NVENC path.
    float value = (floor(clamp(selected, 0.0, 1.0) * 1023.0 + 0.5) + 0.5) / 1023.0;
    return vec4(value, 512.5 / 1023.0, 512.5 / 1023.0, 1.0);
}
