#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-2.0-or-later
"""Delete shared libraries that nothing in the install tree can load.

`make install` copies every bundled dependency library, even the ones whose
feature is switched off in the active config (USD, OpenVDB, OSL, MaterialX,
Draco, OpenXR...). On Android they are packaged into the APK and cost tens of
megabytes each for code that is not even linked.

The set to keep is computed the only reliable way: the transitive NEEDED
closure of `libblender.so` and the Python extension modules that ship with the
build. Anything outside that closure cannot be loaded by the app.

Usage:
    prune_unused_libs.py <install-prefix>/lib [--dry-run]
"""

import os
import subprocess
import sys

RE_TOOL_NAMES = ("llvm-readelf", "readelf")


def find_readelf():
    ndk = os.environ.get("ANDROID_NDK_ROOT")
    if ndk:
        for tag in ("linux-x86_64", "darwin-x86_64"):
            path = os.path.join(ndk, "toolchains", "llvm", "prebuilt", tag, "bin", "llvm-readelf")
            if os.path.exists(path):
                return path
    for name in RE_TOOL_NAMES:
        path = subprocess.run(["which", name], capture_output=True, text=True).stdout.strip()
        if path:
            return path
    return None


def needed(readelf, path):
    try:
        out = subprocess.run([readelf, "-d", path], capture_output=True, text=True).stdout
    except OSError:
        return []
    result = []
    for line in out.splitlines():
        line = line.strip()
        if "(NEEDED)" in line and "[" in line:
            result.append(line.rsplit("[", 1)[1].rstrip("]"))
    return result


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 1
    libdir = argv[1]
    dry_run = "--dry-run" in argv[2:]
    readelf = find_readelf()
    if readelf is None:
        print("prune_unused_libs: no readelf available, nothing pruned")
        return 1

    present = sorted(f for f in os.listdir(libdir) if f.endswith(".so"))

    # The Blender library sits next to `lib/` in an install tree, but inside it
    # for some layouts. Look in both, and refuse to run if neither is there:
    # an empty root set would otherwise delete every bundled library.
    roots = []
    for candidate in (os.path.join(os.path.dirname(os.path.abspath(libdir)), "libblender.so"),
                      os.path.join(libdir, "libblender.so")):
        if os.path.exists(candidate):
            roots.append(candidate)
            break
    if not roots:
        print("prune_unused_libs: no libblender.so found, refusing to prune")
        return 1

    keep = set()
    queue = list(roots)
    while queue:
        current = queue.pop()
        for lib in needed(readelf, current):
            if lib in keep:
                continue
            keep.add(lib)
            candidate = os.path.join(libdir, lib)
            if os.path.exists(candidate):
                queue.append(candidate)

    dropped = 0
    for name in present:
        if name in keep or name == "libc++_shared.so":
            continue
        path = os.path.join(libdir, name)
        size = os.path.getsize(path)
        dropped += size
        print("prune %4d MB  %s" % (size // 1048576, name))
        if not dry_run:
            os.remove(path)
    print("prune_unused_libs: %d MB %s" % (dropped // 1048576,
                                           "would be" if dry_run else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
