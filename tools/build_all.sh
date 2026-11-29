#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT
# Rebuild everything a Zephyr-SMP-on-PolarFire campaign needs: the Zephyr
# kernel itself (forced to 4 cores; NO SRAM relocation - it boots at its
# own board-file address, 0x80000000), the FIM-patched HSS (which now
# runs from L2LIM, 0x08000000, not DDR - see ../hss/PATCH_NOTES.md for
# why that removed the collision this template used to work around), the
# HSS boot image (hss-payload-generator, applied to the Zephyr ELF
# instead of a bare-metal payload), and the final GPT disk image QEMU's
# sd-card model boots from. Output lands in ./build/.
#
# It needs Zephyr, the Zephyr SDK and the xPack riscv-none-elf-gcc the HSS
# build names. With ZEPHYR_BASE unset it builds them into a Docker image
# (tools/Dockerfile.build, once, tagged by the Dockerfile's hash) and runs
# itself there, so a machine with Docker needs nothing else. hfim run and
# hfim build call it that way, through `build:` in ../hfim.yaml.
#
# Usage:
#   ./build_all.sh [SAMPLE_DIR] [WORKDIR]
# or, with a toolchain of your own instead of the image:
#   ZEPHYR_BASE=<path to zephyr repo> \
#   ZEPHYR_PYTHON=<python3 with west+pyelftools+pyyaml installed> \
#     XPACK_CC_DIR=<dir with riscv-none-elf-gcc> \
#     ./build_all.sh [SAMPLE_DIR] [WORKDIR]
#
# With no arguments it builds this template's benchmarks, each into the
# directory its campaigns name:
#   benchmarks/zephyr_pi        -> build/zephyr_pi/
#   benchmarks/zephyr_pktqueue  -> build/zephyr_pktqueue/
# SAMPLE_DIR builds that Zephyr application into build/<its name>/, or
# into WORKDIR when given, against the same config fragment in ../zephyr/.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"

if [ -z "${ZEPHYR_BASE:-}" ]; then
    command -v docker >/dev/null || {
        echo "FAIL: no ZEPHYR_BASE and no docker. Install Docker, or set ZEPHYR_BASE," \
             "ZEPHYR_PYTHON and XPACK_CC_DIR to a toolchain of your own."; exit 1; }
    TAG="$( (sha256sum "$HERE/Dockerfile.build" 2>/dev/null || shasum -a 256 "$HERE/Dockerfile.build") | cut -c1-12)"
    IMAGE="hfim-polarfire-zephyr-build:$TAG"
    # linux/amd64 on every host, emulated on an arm64 one (Apple Silicon):
    # the image is identified by this Dockerfile alone, so the compilers in
    # it must be the same binaries wherever it is built, or one Build
    # Identity would stand for two different toolchains.
    PLATFORM=linux/amd64
    if [ "$(docker image inspect -f '{{.Os}}/{{.Architecture}}' "$IMAGE" 2>/dev/null)" != "$PLATFORM" ]; then
        echo "=== building the toolchain image $IMAGE for $PLATFORM (once; several minutes) ==="
        docker build --platform "$PLATFORM" -t "$IMAGE" -f "$HERE/Dockerfile.build" "$HERE"
    fi
    ARGS=()
    for a in "$@"; do ARGS+=("$(cd "$(dirname "$a")" 2>/dev/null && pwd)/$(basename "$a")"); done
    exec docker run --rm --platform "$PLATFORM" -u "$(id -u):$(id -g)" -e HOME=/tmp \
        -v "$ROOT:$ROOT" -w "$ROOT" "$IMAGE" "$HERE/build_all.sh" ${ARGS[@]+"${ARGS[@]}"}
fi

if [ $# -eq 0 ]; then
    : "${ZEPHYR_BASE:?set ZEPHYR_BASE to a west-initialized zephyr checkout}"
    for bench in zephyr_pi zephyr_pktqueue; do
        "$0" "$ROOT/benchmarks/$bench" "$ROOT/build/$bench"
    done
    exit 0
fi

ZEPHYR_BASE="${ZEPHYR_BASE:?set ZEPHYR_BASE to a west-initialized zephyr checkout}"
ZEPHYR_PYTHON="${ZEPHYR_PYTHON:?set ZEPHYR_PYTHON to a python3 with west+pyelftools+pyyaml}"
XPACK_CC_DIR="${XPACK_CC_DIR:?set XPACK_CC_DIR to a dir containing riscv-none-elf-gcc}"
[ -x "$XPACK_CC_DIR/riscv-none-elf-gcc" ] || { echo "FAIL: $XPACK_CC_DIR/riscv-none-elf-gcc not found or not executable"; exit 1; }

SAMPLE_DIR="$(cd "$1" && pwd)"
WORKDIR="${2:-$ROOT/build/$(basename "$SAMPLE_DIR")}"
mkdir -p "$WORKDIR"

# The three outputs must not depend on where this repository sits: hfim
# keys a Golden by their content, so a build directory written into them
# (DWARF paths, __FILE__ in the HSS asserts, the payload file names the
# payload generator stores) gives every checkout and every Server
# Workspace its own Golden of the same program. Every compile maps this
# repository's root to ".", and the payload generator runs inside
# WORKDIR with relative file names. The assembler does not read gcc's
# -ffile-prefix-map, so the .S files' DWARF (crt.S, vector.S, ...) needs
# its own --debug-prefix-map.
PREFIX_MAP="-ffile-prefix-map=$ROOT=. -Wa,--debug-prefix-map=$ROOT=."
# The Zephyr tree, the Zephyr SDK and the xPack compiler sit outside this
# repository in the native form, wherever their owner installed them, and
# their paths reach the DWARF too. Each maps to a fixed name; a later map
# wins where trees nest, so these come after the repository's.
_map_out() {  # _map_out <dir> <name>
    [ -n "$1" ] && [ -d "$1" ] || return 0
    local d; d="$(cd "$1" && pwd)"
    PREFIX_MAP="$PREFIX_MAP -ffile-prefix-map=$d=$2 -Wa,--debug-prefix-map=$d=$2"
}
_map_out "$ZEPHYR_BASE" zephyr
_map_out "${ZEPHYR_SDK_INSTALL_DIR:-}" zephyr-sdk
_map_out "$XPACK_CC_DIR/.." xpack
# Nothing time-dependent either: anything that stamps a date reads
# SOURCE_DATE_EPOCH, here the time of this repository's last commit.
export SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-$(git -C "$ROOT" log -1 --format=%ct 2>/dev/null || echo 0)}"
export LC_ALL=C TZ=UTC

echo "=== 1/5: Zephyr SMP build ($SAMPLE_DIR) ==="
ZEPHYR_BUILD="$WORKDIR/zephyr_build"
cmake -B "$ZEPHYR_BUILD" -S "$SAMPLE_DIR" -GNinja \
    -DBOARD=mpfs_icicle/polarfire/smp \
    -DPython3_EXECUTABLE="$ZEPHYR_PYTHON" \
    -DEXTRA_CONF_FILE="$ROOT/zephyr/smp_4cpu.conf" \
    -DEXTRA_CFLAGS="$PREFIX_MAP" -DEXTRA_AFLAGS="$PREFIX_MAP" \
    ${ZEPHYR_MODULES+"-DZEPHYR_MODULES=$ZEPHYR_MODULES"}
ninja -C "$ZEPHYR_BUILD"

ENTRY="$(LC_ALL=C readelf -h "$ZEPHYR_BUILD/zephyr/zephyr.elf" | awk '/Entry point/{print $NF}')"
[ "$ENTRY" = "0x80000000" ] || { echo "FAIL: unexpected Zephyr entry point $ENTRY (expected 0x80000000, the SMP board's own unmodified default)"; exit 1; }
cp "$ZEPHYR_BUILD/zephyr/zephyr.elf" "$WORKDIR/zephyr.elf"
# Zephyr leaves links into ZEPHYR_BASE (misc/generated/syscalls_links).
# Built in the Build Image they point at its /opt/zephyr, which the host
# does not have, so whatever copies this build directory on the host
# (hfim keeps a Server Build in its Workspace) finds them dangling. They
# serve only the compile; the cmake -B above makes them again next time.
find "$ZEPHYR_BUILD" -type l -lname "$ZEPHYR_BASE/*" -delete
echo "built: $WORKDIR/zephyr.elf (entry $ENTRY)"

echo "=== 2/5: HSS (upstream clone + FIM patches, no payload embedded yet) ==="
# The HSS Makefiles take no extra flags, so the compiler they find first
# on PATH adds the prefix map.
REPRO_DIR="$WORKDIR/gcc-repro"
mkdir -p "$REPRO_DIR"
cat > "$REPRO_DIR/riscv-none-elf-gcc" <<EOF
#!/bin/bash
exec "$XPACK_CC_DIR/riscv-none-elf-gcc" $PREFIX_MAP "\$@"
EOF
chmod +x "$REPRO_DIR/riscv-none-elf-gcc"
PATH="$REPRO_DIR:$XPACK_CC_DIR:$PATH" CROSS="$REPRO_DIR" bash "$ROOT/hss/build-hss.sh" \
    "$WORKDIR/hss-src" > "$WORKDIR/hss_stage1.log" 2>&1 || true
# Same expected first-pass failure as the baremetal template: the build
# system wants boards/*/payload.o to already exist. Step 4 supplies it.
grep -q "payload.o" "$WORKDIR/hss_stage1.log" \
    || { echo "FAIL: unexpected HSS stage-1 failure, see $WORKDIR/hss_stage1.log"; exit 1; }

echo "=== 3/5: hss-payload-generator (host tool, needs libyaml + libelf) ==="
GEN_DIR="$WORKDIR/hss-src/hss/tools/hss-payload-generator"
if [ ! -x "$GEN_DIR/hss-payload-generator" ]; then
    if [ ! -d "$WORKDIR/yaml-0.2.5" ]; then
        curl -fsSL https://github.com/yaml/libyaml/releases/download/0.2.5/yaml-0.2.5.tar.gz \
            -o "$WORKDIR/yaml.tar.gz"
        tar -xzf "$WORKDIR/yaml.tar.gz" -C "$WORKDIR"
        (cd "$WORKDIR/yaml-0.2.5" && ./configure --prefix="$WORKDIR/yaml-install" -q && make -s -j"$(nproc)" && make -s install)
    fi
    if [ ! -d "$WORKDIR/elfutils-0.191" ]; then
        curl -fsSL https://sourceware.org/elfutils/ftp/0.191/elfutils-0.191.tar.bz2 \
            -o "$WORKDIR/elfutils.tar.bz2"
        tar -xjf "$WORKDIR/elfutils.tar.bz2" -C "$WORKDIR"
        (cd "$WORKDIR/elfutils-0.191" && ./configure --prefix="$WORKDIR/elfutils-install" --disable-debuginfod --disable-libdebuginfod -q)
        make -C "$WORKDIR/elfutils-0.191/lib" -j"$(nproc)"
        make -C "$WORKDIR/elfutils-0.191/libelf" -j"$(nproc)"
    fi
    # Upstream copies descriptor structs whole, uninitialized padding
    # included, into the boot image: the same ELF gave another image on
    # every run. The patch zeroes each descriptor and fills it field by
    # field. Stage 2 reset the HSS tree, so it applies cleanly here.
    ( cd "$WORKDIR/hss-src/hss" && \
      if git apply --reverse --check "$ROOT/hss/payload-generator-zero-padding.patch" 2>/dev/null; then
          echo "already applied: payload-generator-zero-padding.patch"
      else
          git apply "$ROOT/hss/payload-generator-zero-padding.patch"
      fi )
    make -C "$GEN_DIR" clean
    make -C "$GEN_DIR" \
        HOST_INCLUDES="-I$WORKDIR/yaml-install/include -I$WORKDIR/elfutils-0.191/libelf" \
        HOST_LDFLAGS="-L$WORKDIR/yaml-install/lib -Wl,-rpath,$WORKDIR/yaml-install/lib -L$WORKDIR/elfutils-0.191/libelf -Wl,-rpath,$WORKDIR/elfutils-0.191/libelf"
fi
[ -x "$GEN_DIR/hss-payload-generator" ] || { echo "FAIL: hss-payload-generator did not build"; exit 1; }
echo "built: $GEN_DIR/hss-payload-generator"

echo "=== 4/5: embed a dummy payload, relink the HSS, build the real boot image ==="
# The relink also tries hss-envm-wrapper.elf, the image for the eNVM, and
# prints "region 'envm' overflowed" / "collect2: error": that image does
# not fit the 128 KiB eNVM with this HSS. It is not used here (QEMU starts
# hss-l2scratch.elf directly, see ../hss/PATCH_NOTES.md), and the check
# below fails the build if hss-l2scratch.elf itself is missing.
# The HSS build system needs SOME payload.o to link against
# (hss-l2scratch.elf itself never runs this payload for the SD/GPT boot
# path - HSS finds Zephyr's real boot image on the SD card first, see
# ../hss/PATCH_NOTES.md). A single NOP-return byte is enough. Its
# exec-addr is arbitrary and never executed, so it does not need to
# avoid 0x80000000 even though that's also where the real Zephyr boot
# image ends up later - this dummy is dead weight, not a collision risk.
printf '\x00' > "$WORKDIR/dummy_payload.bin"
DUMMY_START=0x80000000
cat > "$WORKDIR/dummy_payload.yaml" <<EOF
set-name: "FIM-Zephyr-Dummy"
hart-entry-points: {u54_1: "$DUMMY_START"}
payloads:
  dummy_payload.bin: {exec-addr: "$DUMMY_START", owner-hart: u54_1, priv-mode: prv_m}
EOF
( cd "$WORKDIR" && "$GEN_DIR/hss-payload-generator" -c dummy_payload.yaml dummy_payload.bin.out )

HSS_TREE="$WORKDIR/hss-src/hss"
mkdir -p "$HSS_TREE/build/boards/mpfs-icicle-kit"
cp "$WORKDIR/dummy_payload.bin.out" "$HSS_TREE/build/boards/mpfs-icicle-kit/payload.bin"
( cd "$HSS_TREE/build/boards/mpfs-icicle-kit" && \
  "$XPACK_CC_DIR/riscv-none-elf-ld" -m elf64lriscv -r -b binary payload.bin -o payload.o )
cp "$WORKDIR/dummy_payload.bin.out" "$HSS_TREE/boards/mpfs-icicle-kit-es/payload.bin"
( cd "$HSS_TREE/boards/mpfs-icicle-kit-es" && \
  "$XPACK_CC_DIR/riscv-none-elf-ld" -m elf64lriscv -r -b binary payload.bin -o payload.o )
"$XPACK_CC_DIR/riscv-none-elf-objcopy" \
    --redefine-sym _binary_payload_bin_start=_binary_payload_bin_start_es \
    --redefine-sym _binary_payload_bin_end=_binary_payload_bin_end_es \
    --redefine-sym _binary_payload_bin_size=_binary_payload_bin_size_es \
    "$HSS_TREE/boards/mpfs-icicle-kit-es/payload.o"

SHIM_DIR="$WORKDIR/gcc-shim"
mkdir -p "$SHIM_DIR"
cat > "$SHIM_DIR/riscv-none-elf-gcc" <<EOF
#!/bin/bash
ARGS=()
for a in "\$@"; do
  case "\$a" in
    *--no-warn-rwx-segments*) continue ;;
    *) ARGS+=("\$a") ;;
  esac
done
exec "$XPACK_CC_DIR/riscv-none-elf-gcc" $PREFIX_MAP -Wno-error=array-bounds -Wno-error=stringop-overflow "\${ARGS[@]}"
EOF
chmod +x "$SHIM_DIR/riscv-none-elf-gcc"

# The relink also tries the eNVM image and fails on it (see above), with
# errors about SoftConsole and java that read as if the build broke. Keep
# them in a log; the check below is what decides.
echo "relinking the HSS (log: $WORKDIR/hss_relink.log; the eNVM image it also"
echo "tries does not fit the 128 KiB eNVM and is not used, so its errors there are expected)"
( cd "$HSS_TREE" && \
  PATH="$SHIM_DIR:$XPACK_CC_DIR:$PATH" CROSS="$SHIM_DIR" \
  make BOARD=mpfs-icicle-kit -j"$(nproc)" ) > "$WORKDIR/hss_relink.log" 2>&1 || true
# Under emulation (this image on an arm64 host) GCC's LTO step cannot write
# to make's jobserver and the link stops ("write jobserver: Bad file
# descriptor"); the objects are all built by then. Link once more without
# the jobserver. The LTO output does not depend on how many jobs ran it.
if [ ! -f "$HSS_TREE/build/hss-l2scratch.elf" ] && grep -q "write jobserver" "$WORKDIR/hss_relink.log"; then
    echo "linking the HSS again without make's jobserver (log: $WORKDIR/hss_relink_j1.log)"
    ( cd "$HSS_TREE" && \
      PATH="$SHIM_DIR:$XPACK_CC_DIR:$PATH" CROSS="$SHIM_DIR" \
      make BOARD=mpfs-icicle-kit -j1 hss-l2scratch.elf ) > "$WORKDIR/hss_relink_j1.log" 2>&1 || true
fi
[ -f "$HSS_TREE/build/hss-l2scratch.elf" ] || { echo "FAIL: hss-l2scratch.elf not built"; exit 1; }
HSS_ENTRY="$(LC_ALL=C readelf -h "$HSS_TREE/build/hss-l2scratch.elf" | awk '/Entry point/{print $NF}')"
# FIM starts every hart at this entry (it reads e_entry from the ELF), so
# it must be L2LIM, where ../hss/fim-qemu-boot-minimal.patch links it.
[ "$((HSS_ENTRY))" -eq "$((0x08000000))" ] || { echo "FAIL: unexpected HSS entry point $HSS_ENTRY (expected 0x08000000, L2LIM - was the patch applied?)"; exit 1; }
cp "$HSS_TREE/build/hss-l2scratch.elf" "$WORKDIR/hss-l2scratch.elf"
echo "built: $WORKDIR/hss-l2scratch.elf (entry $HSS_ENTRY)"

# Now the REAL boot image: Zephyr's own ELF, at its own board-file
# address (0x80000000, no relocation needed - see ../zephyr/README.md),
# entry point taken from the ELF itself (hss-payload-generator ignores
# any exec-addr you give it once the payload is a real linked ELF, and
# says so with a "NOTICE: ... ignoring >>exec-addr=<<" line). One
# owner-hart + 3 secondary-hart entries
# apply skip-opensbi and the same entry point to all 4 U54s.
cat > "$WORKDIR/zephyr_boot.yaml" <<EOF
set-name: "FIM-Zephyr-SMP"
hart-entry-points: {u54_1: "0x80000000", u54_2: "0x80000000", u54_3: "0x80000000", u54_4: "0x80000000"}
payloads:
  zephyr.elf: {exec-addr: "0x80000000", owner-hart: u54_1, secondary-hart: u54_2, secondary-hart: u54_3, secondary-hart: u54_4, priv-mode: prv_m, skip-opensbi: true}
EOF
( cd "$WORKDIR" && "$GEN_DIR/hss-payload-generator" -c zephyr_boot.yaml zephyr_boot.bin )
echo "built: $WORKDIR/zephyr_boot.bin (Zephyr boot image for the GPT partition)"

echo "=== 5/5: GPT disk image ==="
"$ZEPHYR_PYTHON" "$ROOT/tools/make_gpt_image.py" "$WORKDIR/zephyr_boot.bin" "$WORKDIR/zephyr_sd.img"

echo
echo "--- done ---"
echo "  $WORKDIR/zephyr.elf           (Zephyr ELF, symbol/section resolution only)"
echo "  $WORKDIR/hss-l2scratch.elf    (HSS, feed as firmware_path)"
echo "  $WORKDIR/zephyr_sd.img        (GPT disk image, feed as sd_image_path)"
