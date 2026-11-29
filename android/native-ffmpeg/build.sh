#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
bridge_root="$PWD"
ndk=/c/Tools/android-sdk/ndk/28.2.13676358
toolchain="$ndk/toolchains/llvm/prebuilt/windows-x86_64/bin"
export PATH="$toolchain:$bridge_root/.private/msys/usr/bin:$PATH"
export PKG_CONFIG_PATH="$bridge_root/prefix/lib/pkgconfig"
export TMPDIR="$bridge_root/.private/tmp"
export ZIG_GLOBAL_CACHE_DIR="$bridge_root/.private/zig-global"
export ZIG_LOCAL_CACHE_DIR="$bridge_root/.private/zig-local"
mkdir -p "$TMPDIR" "$ZIG_GLOBAL_CACHE_DIR" "$ZIG_LOCAL_CACHE_DIR" build-arm64
export TEMP="$(cygpath -w "$TMPDIR")" TMP="$TEMP"
cd build-arm64
../FFmpeg-094a2f8a2a/configure \
 --target-os=android --enable-cross-compile --arch=aarch64 --cpu=armv8-a \
 --cc="$toolchain/clang.exe --target=aarch64-linux-android23" \
 --ar="$toolchain/llvm-ar.exe" --ranlib="$toolchain/llvm-ranlib.exe" \
 --nm="$toolchain/llvm-nm.exe" --strip="$toolchain/llvm-strip.exe" \
 --pkg-config="$bridge_root/.private/msys/usr/bin/pkgconf.exe" \
 --extra-cflags="--target=aarch64-linux-android23 -fPIC" \
 --extra-ldflags="--target=aarch64-linux-android23 -Wl,-z,max-page-size=16384" \
 --enable-jni --enable-mediacodec --enable-libdav1d --disable-vulkan --disable-autodetect \
 --disable-static --enable-shared --enable-gpl --enable-version3 \
 --disable-doc --disable-programs --disable-avdevice --enable-avfilter \
 --disable-avformat --disable-swscale --enable-swresample --enable-zlib \
 --disable-encoders --enable-encoder=mjpeg,png --disable-network \
 --enable-hardcoded-tables --host-cc="$bridge_root/host-cc"
"$bridge_root/.private/msys/usr/bin/make.exe" -j12 libavcodec/libavcodec.so
