#!/usr/bin/env bash
# cibuildwheel's before-all shell is native; the override invokes this via arch.
set -euo pipefail

if [[ $(uname -s) != Darwin || $(uname -m) != x86_64 ]]; then
    echo "Run this script in an Intel shell on macOS" >&2
    exit 1
fi
repo_root=$(cd "$(dirname "$0")/.." && pwd)
: "${PARI_PREFIX:?cibuildwheel must set the Intel PARI prefix}"

# Keep ARM Homebrew out of the dependency builds.
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
export MACOSX_DEPLOYMENT_TARGET=15.0
export SDKROOT="$(xcrun --sdk macosx --show-sdk-path)"
export LDFLAGS="-arch x86_64"
export GMP_PREFIX=/tmp/cypari2-gmp-x86_64

gmp_version=6.3.0
gmp_sha256=a3c2b80201b89e68616f4ad30bc66aee4927c3ce50e33929ca819d5c43538898
work=$(mktemp -d /tmp/cypari2-intel-gmp.XXXXXX)
trap 'rm -rf "$work"' EXIT
(
    cd "$work"
    archive="gmp-$gmp_version.tar.xz"
    curl --fail --location --retry 3 --connect-timeout 15 --max-time 120 \
        "https://github.com/sagemath/sage/releases/download/10.10/$archive" --output "$archive"
    printf '%s  %s\n' "$gmp_sha256" "$archive" | shasum -a 256 --check
    tar xf "$archive"
    cd "gmp-$gmp_version"
    # Avoid tuning the release wheels to the CPU features Rosetta reports.
    # Let GMP choose its optimization flags for that baseline.
    unset CFLAGS
    CC="cc -arch x86_64" ./configure --prefix="$GMP_PREFIX" --build=core2-apple-darwin --disable-static
    jobs=$(sysctl -n hw.logicalcpu)
    make -j"$jobs"
    make install
)
test "$(lipo -archs "$GMP_PREFIX/lib/libgmp.dylib")" = x86_64

CFLAGS="-arch x86_64 ${CFLAGS:-}" bash "$repo_root/.install-pari.sh"
test "$(lipo -archs "$PARI_PREFIX/lib/libpari.dylib")" = x86_64
otool -L "$PARI_PREFIX/lib/libpari.dylib" | grep -F "$GMP_PREFIX/lib/libgmp"
