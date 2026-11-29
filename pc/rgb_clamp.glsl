// The transport reference is legal full-range RGB before integer quantization.
// Neural restoration kernels can overshoot [0,1]. Clamp at the last RGB hook,
// just as an RGB display output clips, before packing unsigned 10-bit samples.
//!DESC Bridge RGB output bounds
//!HOOK OUTPUT
//!BIND HOOKED

vec4 hook() {
    vec4 color = HOOKED_tex(HOOKED_pos);
    return vec4(clamp(color.rgb, vec3(0.0), vec3(1.0)), color.a);
}
