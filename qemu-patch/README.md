# QEMU fix: SDHCI SDMA destination address above 4GiB

`hfim-template-polarfire-u54` (the embedded-payload template) needs no
QEMU source changes - it never uses the SD-card model at all. This
template does, and needs one small fix to it.

## Why the image must be large, and why that triggers the bug

QEMU's sd-card model (`hw/sd/sd.c`) only negotiates SDHC/SDXC
(block-addressed) mode when the backing image is larger than the 2GiB
SDSC threshold, and additionally requires the image size to be an exact
power of 2. `tools/make_gpt_image.py` builds a 4GiB image for exactly
this reason (see its own header comment). Real Microchip silicon and
this HSS's `mss_mmc.c` driver always send block numbers as the transfer
address - only correct in SDHC/SDXC mode - so the image has to be big
enough to force QEMU into that mode or every read silently
misaddresses.

At that size, QEMU's Cadence-style SDHCI model (`hw/sd/sdhci.c`) drives
enough DMA traffic during a real boot that a destination address needing
more than 32 bits shows up. QEMU only tracked the low 32 bits of the SDMA
destination (`s->sdmasysad`, `uint32_t`) - real Cadence SD4HC silicon (and
this HSS's `mss_mmc.c` driver) additionally use the `SDHC_ADMASYSADDR`
register pair (offset 0x58/0x5c, ostensibly ADMA-only) as a 64-bit SDMA
destination even in plain SDMA mode; QEMU's SDHCI-standard-compliant
model never honored that register for SDMA transfers, so writes there
were silently dropped and every transfer used the pre-DMA-setup default
of `s->sdmasysad` - address 0, in practice - reporting success while
writing to the wrong place.

## The fix

Two copies of the same change, one per QEMU tree (the changed lines are
identical; only context and line numbers differ, and `git apply` refuses
one on the other):

- `fim-qemu-sdhci-sdma64-qemu-9.2.3.patch`: upstream QEMU v9.2.3, the
  version hfim-sim-qemu packages. Upstream 9.2.3 has the bug too: without
  the patch the HSS falls back to its built-in dummy payload and the U54
  ends in `[Fatal]`. With it, the template's campaigns ran on 9.2.3
  (2026-10-02).
- `fim-qemu-sdhci-sdma64.patch`: `github.com/XUANTIE-RV/qemu` branch
  `xuantie-qemu-9.0`, the lab server's build.

What it does:

- Adds a `fim_sdma_high_addr` field to `SDHCIState`
  (`include/hw/sd/sdhci.h`).
- On a write to `SDHC_ADMASYSADDR`/`+4` while SDMA (not ADMA) is the
  selected DMA mode, mirrors the low 32 bits into `sdmasysad` as before
  (unchanged behaviour for every other board model) AND additionally
  records the full 64-bit value into `fim_sdma_high_addr`.
- `sdhci_sdma_transfer_single_block`/`_multi_blocks` use
  `fim_sdma_high_addr` (falling back to `sdmasysad` when it is zero - the
  normal `SDHC_SYSAD`-only path every other board already uses) as the
  real DMA destination.

## Verified twice, independently, with live traces (not just inference)

This patch's necessity was checked harder than any other fix in this
template, precisely because "QEMU has a bug" is the kind of claim that's
easy to get wrong - see the project's own prior history of a QEMU "bug"
that turned out to be spec-mandated behavior, not a defect. A first
attempt to test "does the boot still work without this patch" reported
success without it - but that result turned out to be a build-
contamination artifact: the meson build tree used for the "unpatched"
binary had its source root misresolved to the already-patched checkout,
so the binary tested was never actually unpatched (confirmed via
`meson-info.json` and `strings` on the binary - the FIM-only trace
strings this second check added were present in a build that should not
have had them). A second, genuinely isolated build (independently
verified `strings`-clean of the patch, source root confirmed pointing at
an unpatched copy) reproduced the real failure:

    FIM-TRACE ADMASYSADDR_LO_WRITE admasysaddr=0x000000000803eab8 dma_type=0
    FIM-TRACE SINGLE_DMA sdmasysad=0x00000000 len=512 read=1 cross4g=0

followed by `GPT signature not as expected` / `HSS_Boot_VerifyMagic()
failed` on the HSS console - the driver writes the real destination only
via `ADMASYSADDR`; the actual DMA source (`sdmasysad`, offset 0x00) is
never written and stays at its reset value of 0, so even a BELOW-4GiB
read lands in the wrong place. With the patch applied, the same
instrumented trace on the same scenario:

    FIM-TRACE ADMASYSADDR_HI_WRITE admasysaddr=0x000000103fc00000 fim_high=0x000000103fc00000 dma_type=0
    FIM-TRACE MULTI_DMA_WRITE(to-mem) addr=0x000000103fc00000 sdmasysad=0x3fc00000 len=512 cross4g=1

followed by `Validated GPT Header`, `Validated GPT Partition Entries`,
`Copying 23664 bytes to 0x103fc00000`. Across the full boot, 270 writes
to `ADMASYSADDR` were traced, zero to the standard `SDHC_SYSAD`/ADMA
path (`grep -c ADMA_ENTER` = 0) - this driver never uses anything but
SDMA via `ADMASYSADDR`, confirming the fix's premise rather than an
alternate explanation (e.g. ADMA handling the large transfers instead).

This is also structural, not incidental to one image size:
`hss.config`'s `CONFIG_SERVICE_BOOT_DDR_TARGET_ADDR=0x103FC00000` fixes
the boot image's DDR destination above 4GiB regardless of how large the
SD image file itself is, and `tools/make_gpt_image.py`'s
`partition_start_lba = 2048` fixes the boot partition's position near
the start of the disk regardless of the disk's total size - so the
4GiB-crossing DMA this patch fixes happens on every boot under this
template's design, not only for large payloads.

## Apply

    cd /path/to/qemu                      # v9.2.3, or the XuanTie fork
    git apply /path/to/this/qemu-patch/fim-qemu-sdhci-sdma64-qemu-9.2.3.patch
    # (fim-qemu-sdhci-sdma64.patch for the XuanTie fork)
    # rebuild as usual (ninja -C build, or your existing configure/make flow)

This changes shared QEMU code (`hw/sd/sdhci.c` is not PolarFire-specific),
so a QEMU build used for other templates' campaigns should keep this
patch applied too - it only changes behaviour when a driver writes
`SDHC_ADMASYSADDR` while in SDMA mode, which no other board model in this
tree does today.
