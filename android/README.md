# Upscale Bridge — Android app

The tablet half of [Upscale Bridge](../README.md). It is a fork of
[mpv-android](https://github.com/mpv-android/mpv-android) (MIT, see `LICENSE`):
the player, gestures and track menus come from there; the Bridge session,
pairing, Continue on tablet, tablet-file playback and the player UI are added
on top. Details of the stream contract and the changed sources are in
[`BRIDGE_README.md`](BRIDGE_README.md).

Build with `build-candidate.ps1` (JDK 17 + Android SDK/NDK). `buildscripts/`
is upstream's script set for building libmpv and its dependencies from source.
