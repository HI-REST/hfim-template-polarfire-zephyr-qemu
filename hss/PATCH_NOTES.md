# FIM-patched HSS for Zephyr SMP boot off SD-card/GPT under QEMU

This template boots a real Zephyr SMP kernel (4 U54 cores) the same way
real silicon does: HSS reads a GPT partition table off an SD card, finds
its boot image there, and launches it - not an embedded payload baked
into the HSS binary (that is `hfim-template-polarfire-u54`, a different,
simpler repo).

**This patch set is smaller than an earlier version of this work.** The
first working boot applied 10 changes across QEMU and the HSS - a mix
copied from the baremetal template plus more added while chasing this
SD/GPT path. A full audit (see "What got removed, and why" below)
confirmed only 5 of those 10 are needed (the pair of L2-layout asserts
counted as one change, and it split: one assert stays, one went). The
other 6 existed
because we moved the HSS to a convenient-but-wrong address (DDR,
`0x80000000`) instead of its real address (L2-scratchpad SRAM), and then
kept patching around the collisions and side effects that choice caused.
Once the HSS was moved to where QEMU actually models real memory for it
(L2LIM, `0x08000000` - not DDR, and not the HSS's true silicon address
either, see below), 6 of them turned out to change nothing: reverting
each of the 5 HSS ones individually and re-booting still reached
`u54 State Change: [Running] [Running] [Running] [Running]` every time,
and the sixth (relocating Zephyr) had nothing left to dodge.

## Reproduce

    ./build-hss.sh [WORKDIR]     # -> WORKDIR/hss/build/hss-l2scratch.elf

Pins upstream base `c8e60a9`, applies `fim-qemu-boot-minimal.patch`, sets
`hss.config`, builds.

## The 4 HSS changes that are genuinely necessary (fim-qemu-boot-minimal.patch)

These are 4 changes in 6 hunks across 5 files (change 1 edits two copies
of the linker script). The fifth kept change is in QEMU, not the HSS -
see "Also needed" below. Evidence per change: 2 and 3 were reverted
alone and the boot broke exactly as described; 1 is confirmed from
QEMU's own source plus an upstream patch; 4 from Microchip's own
driver source.

### 1. `boards/mpfs-icicle-kit*/hss-l2scratch.lds` - move `l2zerodevice` into L2LIM

**The real silicon address, confirmed against Microchip's own
documentation** (`polarfire-soc-documentation/knowledge-base/
mpfs-memory-hierarchy.md`): the HSS's L2-scratchpad lives at
`0x0A000000-0x0BFFFFFF`, a window into the same physical L2 cache
reconfigured as SRAM - not DDR, and not the same region as L2LIM either.

**Why the HSS can't stay at its real address under QEMU**: confirmed by
reading `hw/riscv/microchip_pfsoc.c` in both QEMU mainline and the
XuanTie fork this project uses - the `microchip-icicle-kit` machine model
backs `MICROCHIP_PFSOC_L2LIM` with real RAM at `0x08000000`, 32MiB, and
maps nothing at `0x0A000000` at all. This is a genuine, externally
confirmed gap in the current model, not a misunderstanding on our part:
a real patch series sent to `qemu-devel` upstream
("hw/riscv: Restore Microchip...", v2, 24 commits) includes
"hw/riscv: pfsoc: Map the L2 zero device window", whose commit message
says *"HSS uses a window at 0x0a000000 while setting up the L2 cache...
The missing mapping causes the E51 to trap before firmware can
initialize its UART"* - independent confirmation from QEMU's own
maintainers that this gap is real. If/when that series lands in the
XuanTie fork, this hunk becomes unnecessary.

**The fix used here**: since the real address isn't modeled, run the HSS
from `0x08000000` (L2LIM) instead - a region QEMU DOES back with real
RAM, 32MiB of it against the ~318KiB (138788 text + 30064 data + 157104
bss) the HSS actually needs. This is NOT the same choice as the earlier
version of this work, which moved the HSS to `0x80000000` (DDR) - the
very start of the address range every standard RISC-V payload (Zephyr,
Linux, FreeRTOS, u-Boot) uses by convention for its own kernel/SRAM. That
choice, not any bug in Zephyr, is what forced a second patch elsewhwere
(relocating Zephyr's own SRAM to `0x81000000` to dodge the collision) -
see "What got removed" below. L2LIM has no such convention pointed at
it, so nothing collides.

**Boot-command consequence**: the reset vector for ALL FIVE harts (E51 +
4x U54) must point at `0x08000000`, not `0x80000000` - `_start` is the
shared entry point every hart executes; the U54s run the HSS's own
`crt.S` (install trap handler, wait on IPI) before the HSS later
redirects them to the actual payload via the PMP handshake. Pointing a
U54's reset vector straight at the payload skips that handshake entirely
and the hart never launches correctly.

    -device loader,addr=0x8000000,cpu-num=0   # E51
    -device loader,addr=0x8000000,cpu-num=1   # u54_1
    -device loader,addr=0x8000000,cpu-num=2   # u54_2
    -device loader,addr=0x8000000,cpu-num=3   # u54_3
    -device loader,addr=0x8000000,cpu-num=4   # u54_4

**Note - this is a deliberate QEMU-only shortcut, not a real-silicon
reset vector.** The TRM documents the actual hardware reset vector as
`0x2022_0000` (eNVM, the boot ROM every hart really starts from), which
QEMU's own `microchip_pfsoc.c` models correctly as the default
`resetvec` property. `-device loader,addr=...,cpu-num=N` bypasses that
entirely - it's QEMU's generic-loader mechanism forcing each hart's PC
directly via `cpu_set_pc()`, skipping the "boot from eNVM, then jump
elsewhere" step real silicon takes. This works and is not a bug - every
hart still ends up running the same shared HSS code either way - but
it's worth being explicit that it's a simplification of how a real chip
actually starts, not a replica of it. (The eNVM is also only 128KiB,
while this HSS build needs ~318KiB including .bss, so loading the actual HSS binary
into the real eNVM address wouldn't fit without further changes - this
was not tested as an alternative.)

### 2. `init/hss_ddr_init.c` - neutralise the L2-scratchpad size assert

Two asserts guard `HSS_DDRPrintL2CacheWaysConfig()`. Only the SECOND is
real: `_hss_end <= libero_l2_end` checks the HSS's own binary fits within
the configured L2-scratchpad size (`scratch_ways * 128KiB`). QEMU's boot
log reports `"L2-Scratchpad: 1 way (128 KiB)"`; the HSS binary measures
136KiB up to `_hss_end` (confirmed: `_hss_end - __l2_start = 0x21f74`;
the ~318KiB figure elsewhere also counts .bss) - it genuinely does
not fit in 128KiB under this model. Reverting only this assert and
re-booting reproduces the exact failure:
`init/hss_ddr_init.c:130: HSS_DDRPrintL2CacheWaysConfig() Assertion
failed: (uintptr_t)&_hss_end <= libero_l2_end`. Kept disabled.

(The FIRST assert - `_hss_start == __l2_start` - is vestigial: the
linker script itself guarantees it via `PROVIDE(__l2_start =
ORIGIN(l2zerodevice)); . = __l2_start; PROVIDE(_hss_start = .);`, so it
can never fail. Restoring it changes nothing; see "What got removed".)

### 3. `services/ddr/ddr_api.c` - publish `EVENT_DDR_TRAINED` directly on the E51

On real hardware the E51 delegates DDR PHY training to u54_1 via an IPI
(`IPI_Send(HSS_HART_U54_1, IPI_MSG_DDR_TRAIN, ...)`), which drives real
PLL-lock and ADD_CMD sequencing against a physical DDR PHY. QEMU models
DDR as plain RAM with no PHY and no training state machine at all -
confirmed both by re-testing (reverting this hunk hangs u54_1 forever at
`[SetupPMP] -> [SetupPMPComplete]`, `Timeout after 5261 iterations ->
[Error] -> WARNING: Boot Error`, while u54_2/3/4 proceed without it) and
by independent confirmation from the same upstream QEMU patch series
mentioned above: "hw/misc: pfsoc: Support DDR training with newer HSS"
states *"HSS v2024.06 performs DDR and SGMII initialization through the
DMC register window... the existing model exposes only a few fixed
training results, so newer HSS stalls while waiting for PVT, PLL, DLL,
ADDCMD, and verification status."* This is structurally unavoidable
under any simulator that doesn't model a full DDR PHY/DMC, not a gap
specific to our understanding or to this fork.

### 4. `baremetal/.../mss_mmc.c` - reissue CMD16 (SET_BLOCKLEN) after the SCR read

Reading the SD card's SCR register issues `CMD16 SET_BLOCKLEN(8)` for
that one 8-byte transfer and never restores it. Confirmed against
Microchip's own current public source
(`github.com/polarfire-soc/polarfire-soc-bare-metal-library`, `master`)
line by line: `set_sd_host_device_bus_mode()`, the function that runs
immediately after the SCR read, contains no `SD_CMD_16` call anywhere in
its body - the blocklen genuinely stays at 8 bytes. QEMU's sd-card model
(`hw/sd/sd.c`) treats CMD16 as authoritative for `blk_len`; real
hardware's own SRS01 register governs actual transfer size per
transaction regardless of what CMD16 last said, so the bug is invisible
there. This is a real, confirmed bug in Microchip's driver, independent
of anything about QEMU or our own understanding - the driver's own eMMC
init path already reissues CMD16 the same way after ITS size-8 read
(`cif_send_cmd(BLK_SIZE, SD_CMD_16, ...)` near line 463), so this hunk
mirrors an existing, correct pattern the SD path simply never applied.

## What got removed, and why (empirically, not just by argument)

Each of these 5 HSS changes was reverted individually on top of the 4
kept above, rebuilt, and re-booted with the real philosophers/SD-GPT
scenario. Every one reached `[Running] [Running] [Running] [Running]`
unchanged (the sixth removed change, the Zephyr SRAM overlay, is covered
in `../zephyr/README.md`):

- **`-flto=auto -ffat-lto-objects -fwhole-program` disabled in
  `application/rules.mk`.** The earlier justification ("LTO
  constant-folds `pBootImage` to NULL") did not reproduce: two
  independent re-boots with LTO/whole-program re-enabled, on top of the
  L2LIM relocation, both launched cleanly. Whatever miscompilation this
  was chasing was specific to the HSS living inside DDR (where it likely
  aliased with something else in the same 32MB link region) - it does
  not reproduce once the HSS is isolated in L2LIM.
- **`services/ddr/ddr_service.c` - the `EVENT_IPI_INITIALIZED` gate
  before `HSS_DDR_Train()`.** The removed comment claimed this event
  "is never published anywhere in this tree." That was false and
  checkable against our own evidence: `IPI_QueuesInit()`
  (`modules/ssmb/ipi/ssmb_ipi.c:522`) publishes it, is registered in
  `globalInitFunctions[]` (`application/hart0/hss_registry.c:288`, the
  E51's unconditional init sequence), and a previously captured boot log
  already contained `"Initializing IPI Queues (3304 bytes @
  80037380)..."` running successfully - contradicting the patch's own
  premise before this audit ever re-tested it. Restoring the original
  gate and re-booting confirms it: `ZeroInit` passes cleanly with no
  patch needed.
- **`services/startup/startup_service.c` - forcing `if (1)` instead of
  the DDR-trained-or-not-in-DDR gate.** Redundant with fix #3 above:
  once `EVENT_DDR_TRAINED` is published directly (fix #3, kept), the
  gate's own OR condition is already satisfied through its second term.
  Restoring the original gate changes nothing.
- **`services/boot/hss_boot_service.c` - dropping the
  `EVENT_DDR_TRAINED && EVENT_STARTUP_COMPLETE` gate in
  `boot_init_handler` to just `EVENT_STARTUP_COMPLETE`.** Same
  redundancy as the previous item, same result restoring it.
- **`init/hss_ddr_init.c` - the FIRST assert
  (`&_hss_start == &__l2_start`).** Vestigial, see note under fix #2
  above - restoring it cannot fail given how the linker script defines
  those symbols.

None of these were bugs in QEMU, the HSS, or Zephyr. They were
consequences of one earlier shortcut - moving the HSS to DDR "because
memory exists there under QEMU" instead of first checking what QEMU
actually models near the HSS's real silicon address - each patched
around individually as its own downstream symptom appeared, without
ever revisiting the root cause. Fixing the root cause (L2LIM instead of
DDR) made all of them disappear at once.

## Confirmed across more than one sample (not just philosophers)

The 4-change HSS above was also rebuilt and re-booted against two other
Zephyr samples, both with the SAME `smp_4cpu.conf` fragment (no other
changes), to check the L2LIM fix generalizes rather than being tuned to
`philosophers`' specific size/layout:

- `hello_world` (SMP, forced to 4 cores): 494KB ELF, booted to
  `[Running] x4`, UART1 printed
  `"Hello World! mpfs_icicle/polarfire/smp"`.
- `synchronization` (SMP, forced to 4 cores): 529KB ELF, booted to
  `[Running] x4`, UART1 showed real cross-core thread migration
  (`thread_b` moving cpu 0 -> cpu 2).

Both linked at `0x80000000` unmodified (no SRAM relocation, same as
`philosophers`), inside the `ddr` region's 32MB window the HSS's own
linker script reserves - nowhere near the 1GiB `DRAM_LO` ceiling QEMU
models, so this range has headroom well beyond what any of this
template's current samples need. This was not pushed to a payload size
near that ceiling; the largest tested (`synchronization`, 529KB) is
still a small fraction of it.

## Known gap: no `fence.i` before jumping to the payload (QEMU hides this; real silicon might not)

An audit against PolarFire SoC's official reference manual (Microchip
document DS60001702S, "PolarFire SoC FPGA MSS Technical Reference
Manual") checked every other piece an SMP boot needs beyond memory
placement - PLIC, CLINT, the PMP handshake, hart topology, reset
vectors, and cache coherence - against the real spec, not just against
what QEMU happens to accept. Five of those six matched the spec exactly
(see the project's own investigation notes for detail); this one did
not, and it's worth carrying forward explicitly because QEMU cannot
ever catch it if it's real.

**What the TRM says**: dCache is kept coherent across cores by a
directory-based coherence manager inside the L2 (over the TileLink
interconnect) - Zephyr genuinely does not need to do anything special
for cores to see each other's writes to shared DDR data. The **iCache
is explicitly documented as NOT coherent**: *"Writes to iCache must be
synchronized with the instruction fetch stream by executing the FENCE.I
instruction."* This matters here because the HSS copies Zephyr's entire
ELF into DDR and then redirects a U54 to execute it - textbook
"another core wrote the instructions this core is about to run."

**What the actual jump code does**: confirmed by reading
`services/goto/goto_service.c` (the function `IPI_MSG_GOTO`'s M-mode
path calls - reached via `HSS_U54_HandleIPI()` in
`application/hart1-4/u54_handle_ipi.c`, the same handler this
template's boot image's `priv-mode: prv_m` setting routes through):
`csr_write(mepc, *((void **)p_extended_buffer))` followed immediately
by a bare `asm("mret")`. **No `fence.i` anywhere in this path.** The
only `fence.i` in the whole HSS boot flow is in `application/crt.S`'s
`_reset_regs`, which runs once at the very start of `_start` - before
any payload has been copied into memory, so it cannot be the one that
matters here.

**Why this has never caused a visible failure under QEMU**: QEMU-TCG
does not model caches at all - there is no concept of "this hart's
private iCache still holds the old bytes" for anything to go wrong.
Every hart sees writes to guest RAM immediately, unconditionally. A
missing `fence.i` that would genuinely cause a real U54 to execute
stale/garbage instructions on physical silicon is therefore
**structurally invisible to every test this template can run under
QEMU** - passing tests here say nothing about whether this is safe on
real hardware.

**Status**: not fixed, not something this template's QEMU-only patches
can fix (it isn't a QEMU bug - it would need to be a change to the
upstream HSS's `goto_service.c`, or documented as accepted risk).
Recorded here so it isn't rediscovered as a surprise, and isn't
silently assumed safe just because QEMU boots cleanly. If this template
is ever used against real Icicle Kit hardware, this is the first thing
to check if a U54 boot works under QEMU but hangs/crashes on physical
silicon.

## Also needed, but NOT in this patch (lives in the QEMU checkout, not the HSS)

`../qemu-patch/fim-qemu-sdhci-sdma64.patch` - fixes a real SDMA
addressing bug in QEMU's own `hw/sd/sdhci.c`, unrelated to where the HSS
or Zephyr live in memory. See `../qemu-patch/README.md` - this one was
independently re-confirmed necessary (a second, methodologically
corrected test after an earlier "doesn't seem needed" result turned out
to be a build-contamination artifact, not a real finding).

## Config (hss.config)

Same as the baremetal template's: non-es `mpfs-icicle-kit` defconfig,
`SERVICE_BOOT` + `USE_PAYLOAD` on, `CONFIG_SERVICE_BOOT_MMC_USE_GPT=y`,
DDR training left enabled in config but short-circuited in code (fix #3),
`TINYCLI` off. The SD/GPT boot source is HSS's own MMC boot-service probe
order (QSPI -> SPI -> MMC -> embedded payload); no separate config flag
switches it on, it is simply the first source that finds a valid GPT
boot partition.
