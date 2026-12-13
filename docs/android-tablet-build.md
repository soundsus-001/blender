# Building Blender for Android tablets (fork notes)

This fork builds the official `android` branch (GHOST on SDL3, Vulkan only) into a
tablet-friendly APK, with touch gesture navigation and a parametric modeling toolkit
enabled by default.

Produced APK: `app-release.apk`, 293 MiB, `org.blender.blender`, `minSdk 29`,
`arm64-v8a`, debug-signed, version `5.3.0-alpha`.

## What this fork adds

| Area | Change |
| --- | --- |
| Input | Two-finger orbit (middle mouse drag), pinch to zoom (wheel), single finger tap/drag as left mouse button, in `intern/ghost/intern/GHOST_SystemSDL.cc`. SDL's own touch to mouse emulation is discarded so gestures never conflict. |
| File access | Storage Access Framework bridge (`source/creator/creator_android_saf*`), so the file browser opens Android's document picker for opening/saving `.blend` files and importing/exporting assets. |
| Modeling | `scripts/addons_core/parametric_toolkit`: dimension-driven box/cylinder primitives with a sidebar panel, rebuild-in-place from stored custom properties. Enabled by default in `BKE_blendfile_userdef_from_defaults()`. |
| Build | Vulkan 1.4.341 headers, target (not host) Python for install rules, NDK r30 compatibility. |

## Prerequisites

* Android SDK with `platforms/android-36` and `build-tools/36.0.0`
* Android NDK r30 (`30.0.16248370`) or newer
* A JDK with `javac` (**21 recommended**; JDK 25 on Fedora is JRE-only and Gradle
  fails with `Toolchain ... does not provide the required capabilities: [JAVA_COMPILER]`)
* `lib/android_arm64` (target deps) **and** `lib/linux_x64` (host tools) submodules

## Gotchas that cost time

1. **Git LFS.** Blender 5.x stores `startup.blend`, brushes, icons, `gradle-wrapper.jar`
   and every `.a`/`.so` in the dependency submodules in LFS. Without LFS the build stops
   at *"Detected incomplete startup blend"* or fails later with
   `libzstd.a:1: unknown directive: version`. GitHub's LFS mirror for the fork does not
   serve the objects; `https://projects.blender.org/<repo>.git/info/lfs/objects/batch`
   serves them anonymously. `lib/android_arm64` is ~980 MB of LFS content,
   `lib/linux_x64` ~2.1 GB. Fetching them also drops the executable bit, so
   `git ls-files -s | awk '$1=="100755"'` needs a `chmod +x` pass afterwards
   (otherwise `oslc` fails with *permission denied*).
2. **Vulkan headers.** `platform_unix.cmake` uses the NDK sysroot's `vulkan_core.h` for
   Android, but the prebuilt deps and GHOST need Vulkan 1.4.341 while NDK r30 ships
   1.4.335. Copy a matching `vulkan_core.h` + `vk_video/` into
   `lib/android_arm64/vulkan/include/` (they are picked up before the sysroot).
3. **Python install rules.** When cross-compiling, `PYTHON_EXECUTABLE` is overridden to
   the *host* interpreter, so `install` ships the host binary into the APK. The fork
   keeps `PYTHON_EXECUTABLE_TARGET` for the install rules.
4. **`CMAKE_INSTALL_PREFIX`.** `make android arm64 release` installs to `/usr/local` by
   default; pass `BUILD_CMAKE_ARGS=-DCMAKE_INSTALL_PREFIX=$PWD/build_android_arm64_release/bin`.
5. **Symbol shims.** NDK r30's libc++ already exports
   `std::__ndk1::__hash_memory` and ships `std::atomic_ref`, so the r28-era compat shim
   and the extra `symbols_unix.map` entry are not needed (and break the link).
6. **Disk.** `libblender.so` is 1.8 GB unstripped; `llvm-strip --strip-unneeded` takes it
   to 148 MB before staging the APK.

## Build

```bash
git submodule update --init --recursive
# fetch LFS objects (see gotchas), then:

export ANDROID_HOME=$HOME/Android/Sdk
export ANDROID_NDK_ROOT=$HOME/Android/Sdk/ndk/30.0.16248370
export BUILD_CMAKE_ARGS=-DCMAKE_INSTALL_PREFIX=$PWD/../build_android_arm64_release/bin
make android arm64 release NPROCS=$(nproc)

cd ../build_android_arm64_release
$ANDROID_NDK_ROOT/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-strip --strip-unneeded bin/libblender.so
JAVA_HOME=/path/to/jdk-21 cmake --build . --target gradle_assemble
# -> gradle/app/build/outputs/apk/release/app-release.apk
```

The APK is debug signed, so install it with *Install unknown apps* allowed for the file
manager used to open it.

## APK size

293 MiB with all optional libraries. The bulk is native code that is already stripped:

| Component | Size |
| --- | --- |
| `libblender.so` | 155 MB |
| `libopenvdb.so` | 98 MB |
| `libusd_ms.so` | 72 MB |
| `libOpenImageDenoise_core.so` | 47 MB |
| OSL (`liboslexec`/`liboslcomp`) | 63 MB |
| Python + stdlib + `pxr` bindings | ~187 MB (in assets) |

A "modeling only" build with `WITH_USD=OFF`, `WITH_OPENVDB=OFF`,
`WITH_CYCLES_OSL=OFF` and `WITH_OPENIMAGEDENOISE=OFF` would drop roughly 280 MB of
native code at the cost of USD import/export, volume/remesh tools and OSL shading.

## Touch controls

| Gesture | Action |
| --- | --- |
| Tap | Left click (UI buttons, menus, selection) |
| Drag, one finger | Left button drag (panel resize, value drag) |
| Drag, two fingers | Orbit (middle mouse drag) |
| Pinch, two fingers | Zoom (mouse wheel) |
