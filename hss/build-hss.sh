#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT
# Reproducibly build the FIM-patched Microchip HSS that boots Zephyr SMP
# off a real SD-card/GPT image on PolarFire, under QEMU.
#
# Applies ONE patch (fim-qemu-boot-minimal.patch): the 4 HSS changes
# that are genuinely necessary to boot under QEMU on this SD/GPT path
# (the fifth kept change is QEMU's own, in ../qemu-patch/). An earlier
# round of this work carried 10 changes; the 5 HSS ones that went were
# audited and disproven as needed: reverting each one individually
# (LTO re-enabled, the IPI-initialized gate restored, two redundant
# DDR-trained gates restored, one vestigial assert restored) and re-booting still reached
# "u54 State Change: [Running] [Running] [Running] [Running]" every
# time. See PATCH_NOTES.md for the per-hunk evidence and the full
# audit trail (what was reverted, what broke, what didn't).
#
# Usage:  ./build-hss.sh [WORKDIR]
# Output: $WORKDIR/hss/build/hss-l2scratch.elf
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
WORKDIR="${1:-/tmp/hss-zephyr-build}"

HSS_REPO="https://github.com/polarfire-soc/hart-software-services.git"
HSS_BASE="c8e60a911688f2359c91ad7601e2422ee68ed1fe"

# The HSS build hardcodes riscv-none-elf-gcc (xPack), not any other
# RISC-V cross-gcc - see ../tools/build_all.sh's XPACK_CC_DIR.
CROSS="${CROSS:?set CROSS to a dir containing riscv-none-elf-gcc (xPack 12.x)}"
[ -x "$CROSS/riscv-none-elf-gcc" ] || { echo "FAIL: $CROSS/riscv-none-elf-gcc not found or not executable"; exit 1; }
export PATH="$CROSS:$PATH"

mkdir -p "$WORKDIR"
cd "$WORKDIR"
if [ ! -d hss/.git ]; then
    git clone "$HSS_REPO" hss
fi
cd hss
git fetch --depth 1 origin "$HSS_BASE" 2>/dev/null || git fetch origin
git checkout -f "$HSS_BASE"
git clean -fdx >/dev/null 2>&1 || true

# The tree was just reset and cleaned, so the patch cannot already be
# applied: a failure here means the base moved. Stop rather than build an
# unpatched HSS that fails to boot with nothing saying why.
git apply "$HERE/fim-qemu-boot-minimal.patch" \
    || { echo "FAIL: fim-qemu-boot-minimal.patch does not apply to $HSS_BASE"; exit 1; }
echo "applied: fim-qemu-boot-minimal.patch"

# The tree ships prebuilt .dtb files that make thinks depend on their .dts,
# and services/opensbi/Makefile stops with "Rebuilding the DTB is not
# supported" when a .dts is newer. A fresh checkout writes both within the
# same moment, so which one comes out newer is down to timing: a build
# failed on one benchmark and passed on the next. Make every .dtb newer.
find . -name '*.dtb' -exec touch {} +

cp "$HERE/hss.config" .config

make BOARD=mpfs-icicle-kit -j"$(nproc)"

echo "--- built ---"
ls -la "$WORKDIR/hss/build/hss-l2scratch.elf"
