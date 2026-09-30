# Zephyr SMP boot via SD-card GPT: investigation log

> **2026-09-19 update: the memory-map decision in this document was
> later found to be a shortcut, not the correct fix, and has been
> replaced.** This log's Bug #4 moved the HSS to `0x80000000` (DDR)
> "because memory exists there under QEMU" without first checking what
> QEMU actually models near the HSS's real silicon address, then moved
> Zephyr to `0x81000000` to dodge the resulting collision. A later audit
> found QEMU DOES model real RAM at `0x08000000` (L2LIM) - close to
> where the HSS actually lives in silicon (`0x0A000000`, per Microchip's
> own documentation) - and that running the HSS from there instead
> removes the collision entirely: Zephyr boots unmodified at its own
> board-file address, and the same audit found 5 of the other patches
> documented below (the LTO fix, one of two DDR-layout asserts, and
> three redundant DDR-trained gates) were never actually necessary
> either - reverting each individually and re-booting still reached
> `[Running] x4`. 5 of the 10 changes below survived that audit (4 in
> the HSS, 1 in QEMU).
> **Read `hss/PATCH_NOTES.md` and `zephyr/README.md` for the current,
> correct design and the evidence behind it - this file is kept as the
> historical record of how the investigation got here, not as the
> current recipe.**

Status: **fully working, including verified console output**. Zephyr RTOS
SMP (4x U54) boots via the same MMC/SD-card GPT boot path real silicon
uses - confirmed live: `u54 State Change: [Running] [Running] [Running]
[Running]`, and confirmed producing real SMP application output (the
`philosophers` sample's six philosopher threads genuinely eating/thinking/
starving across the four cores) once its console UART is wired to a
visible QEMU chardev. This documents the real, multi-session investigation
that got there, including five real bugs/gaps found and fixed or explained
(two in QEMU itself, two in the HSS/boot-image config, one a QEMU CLI
wiring gap rather than a bug) and one dead end (a race/reentrancy theory
that looked promising but was disproven).

Nothing here has been folded into the template's `tools/`/`hss/` yet. This
file exists so the investigation doesn't have to be redone from scratch, and
so the working recipe is captured before it's promoted into the template
proper.

## Why SD-card boot instead of the embedded-payload path

The HSS tries boot sources in order: QSPI -> SPI -> MMC -> Payload (embedded
in the binary). Payload is explicitly a QEMU-testing fallback in the HSS's
own source; MMC/SD with a GPT partition is the real-hardware path. This
template currently only exercises Payload. Embedding Zephyr directly (504KB)
overflows the `dtim` link region reserved for the embedded path, which is
what pushed this investigation toward SD-card boot in the first place - it
isn't just "more realistic", it's also the only path with enough room.

## Setup that was built

- Zephyr SMP build: `mpfs_icicle/polarfire/smp` board, `philosophers` sample,
  `CONFIG_RISCV_PRIVILEGED=y` (pure M-mode, no SBI dependency).
- `hss-payload-generator` YAML (`/tmp/zephyr_payload_v3.yaml` on the server):
  one payload owned by `u54_1`, with `secondary-hart: u54_2/3/4` and
  `skip-opensbi: true` - see bug #3 below for why the secondary-hart lines
  are required, not optional.
- A from-scratch GPT disk image builder (`make_gpt_image.py`, pure Python, no
  `sgdisk`/`parted`/sudo available on the server) producing a 4GiB raw image
  (must be a power of 2 - QEMU's sd-card model rejects other sizes) with the
  boot image in a partition typed with the GUID
  `21686148-6449-6E6F-744E656564454649` (the "BIOS boot partition" GUID -
  confirmed by reading the HSS's `gpt.c`, not board-specific).
- QEMU boot command (XuanTie fork, `microchip-icicle-kit` machine):
  ```
  qemu-system-riscv64 -M microchip-icicle-kit -smp 5 -m 2G -bios none -nographic \
    -device loader,file=<hss.elf> \
    -drive if=sd,file=<gpt.img>,format=raw \
    -device loader,addr=0x80000000,cpu-num=0 \
    -device loader,addr=0x80000000,cpu-num=1 \
    -device loader,addr=0x80000000,cpu-num=2 \
    -device loader,addr=0x80000000,cpu-num=3 \
    -device loader,addr=0x80000000,cpu-num=4
  ```

## Bugs found and fixed

### 1. QEMU Cadence SDHCI: SDMA destination address wrong for >4GiB targets

Microchip's real driver (`mss_mmc.c`) writes the 64-bit SDMA destination
address through offset 0x58/0x5c of the SDHCI register block. QEMU's generic
SDHCI model (`hw/sd/sdhci.c`) treats that same offset as `SDHC_ADMASYSADDR`
(the ADMA descriptor-table address), which is never consulted by the SDMA
transfer path (`sdhci_sdma_transfer_single_block`/`multi_blocks`, which only
look at `s->sdmasysad`, offset 0x00 - a register the Microchip driver never
writes at all). Confirmed live with GDB: the DMA registers were all
programmed correctly, QEMU reported transfer success, but the destination
memory stayed all zeros.

A first fix (mirroring the low 32 bits into `sdmasysad` on every
`SDHC_ADMASYSADDR` write when SDMA mode is selected) fixed reads below 4GiB,
but Zephyr's real boot-image copy target (`0x103fc00000`, per
`CONFIG_SERVICE_BOOT_DDR_TARGET_ADDR`) is above 4GiB, and `sdmasysad` is
`uint32_t` (matches the real SDHCI spec - widening it would touch migration
state shared by every SDHCI board model in QEMU, not worth the blast radius).
Final fix: a new field `fim_sdma_high_addr` (uint64_t) on `SDHCIState`,
populated from the same `SDHC_ADMASYSADDR` write when SDMA mode is active,
used by `sdhci_sdma_transfer_single_block`/`multi_blocks` as the real DMA
target address (falls back to `sdmasysad` when zero, so nothing else in QEMU
using standard `SDHC_SYSAD` addressing is affected).

Files: `~/xuantie/qemu/hw/sd/sdhci.c`,
`~/xuantie/qemu/include/hw/sd/sdhci.h` (on the server; not
copied into this repo, not upstreamed, not committed to the QEMU checkout's
own git history - it's an uncommitted working-tree patch on the server as of
this writing).

Verified: GPT header, GPT partition entries, and the full 22416-byte
`HSS_BootImage` read back correctly after this fix; magic validates.

### 2. HSS: DDR-training gate never satisfied under QEMU with real ZI chunks

`boot_zero_init_chunks_handler` (`hss_boot_service.c`) waits on
`EVENT_DDR_TRAINED` for any ZI chunk targeting DDR before zero-initializing
it. `EVENT_DDR_TRAINED` is published by `HSS_DDR_Train()`, called from
`ddr_service.c`'s `ddr_init_handler` - but only after
`EVENT_IPI_INITIALIZED`, which is never published anywhere in this HSS
source tree. This went unnoticed by the embedded-payload path (this
template's existing bare-metal payload has no ZI chunks in DDR), but Zephyr's
boot image does have real ZI chunks, exposing the dead gate as an infinite
wait.

Fix: `ddr_init_handler` now calls `HSS_DDR_Train()` unconditionally instead
of gating on `EVENT_IPI_INITIALIZED`. `HSS_DDR_Train()` itself already had an
earlier FIM patch (from prior work on this template) that just publishes
`EVENT_DDR_TRAINED` directly under QEMU (no real DDR PHY to train), so this
is a one-line change removing a gate that could never open.

File: `/tmp/template-test-build/hss-src/hss/services/ddr/ddr_service.c` on
the server (not yet copied into `hss/fim-qemu-hss.patch` in this repo).

Verified: ZI chunks process and complete (`ZeroInit -> Download` transition
observed for the bare-metal-equivalent single-hart case).

### 3. `skip-opensbi` flag only applied to the owner hart

`hss-payload-generator`'s YAML lets one payload declare `owner-hart` plus
`secondary-hart` entries for harts sharing the same image/entry point.
`BOOT_FLAG_SKIP_OPENSBI` is a per-hart flag in the generated
`HSS_BootImage`, and `register_harts()`/`boot_opensbi_init_handler()` in
`hss_boot_service.c` check it per-peer
(`pBootImage->hart[peer-1].flags & BOOT_FLAG_SKIP_OPENSBI`). Putting
`skip-opensbi: true` only on the single `payloads:` entry (implicitly the
owner hart, u54_1) left u54_2/3/4 without the flag, so they still went
through the full `sbi_init()` OpenSBI bring-up (including PMU
initialization) instead of jumping straight to Zephyr - which hung
indefinitely inside OpenSBI's PMU-counter probing under QEMU's `xuantie`/c906
CPU model (a separate, real fidelity gap between what OpenSBI expects to
probe and what this QEMU CPU model reports - not something this template's
scope chased further, since the actual fix is not going through that code
path at all).

Fix: added `secondary-hart: u54_2, secondary-hart: u54_3, secondary-hart: u54_4`
to the payload's YAML entry so the flag applies to all four.

Verified: HSS log shows `BOOT_FLAG_SKIP_OPENSBI found` for u54_1 through
u54_4 (previously only u54_1).

## Bug #4 (root cause of the ZeroInit stall): Zephyr's default load address
## overlaps the HSS's own code in DDR

**This was the real blocker, and it's fixed. Zephyr boots to `Running` on
all 4 harts as of this writing.**

With bugs #1-3 fixed, boot reliably reached `[SetupPMPComplete] ->
[ZeroInit]` for all four U54s and then stalled - previously misdiagnosed
(see "dead end" section below) as a 4-hart concurrency race. It wasn't.

**Root cause**: the FIM patch to `hss-l2scratch.lds` (see bug fix history
predating this file - `l2zerodevice (rwx): ORIGIN = 0x80000000, LENGTH =
16m`, changed from its original `0x0A000000` to make the HSS itself
loadable/runnable under QEMU) means the HSS's own code lives at
`0x80000000`-`0x81000000` in DDR *while it is running on the E51*. Zephyr's
board device tree (`boards/microchip/mpfs_icicle/mpfs_icicle.dts` in the
Zephyr tree, via `dts/riscv/microchip/mpfs.dtsi`) declares `sram1:
memory@80000000 { reg = <0x80000000 0x800000>; }` - i.e. Zephyr's own
build system computes `CONFIG_SRAM_BASE_ADDRESS=0x80000000` and links its
`.text` there, same as the `exec-addr: '0x80000000'` used in every YAML
config up to this point. **Copying Zephyr's boot-image chunks to
`0x80000000` overwrites the HSS's own running code** - concretely, the
HSS's `_trap_handler` (`crt.S`, installed at `0x800000d8`) gets clobbered a
few instructions in by one of Zephyr's own boot chunks (chunk 2 of
`zephyr_payload_v3.bin`/`zephyr_payload_altpath.bin`: `execAddr=0x80000020,
size=334`, which covers `0x800000e0` - confirmed by parsing the chunk table
directly, both `struct HSS_BootChunkDesc` and `HSS_BootZIChunkDesc` layouts
are `owner(4)+pad(4)+addr(8)+size(8)[+crc32(4)+pad(4)]`, not what a naive
read of the source field order suggests, since C struct alignment inserts
padding). The corrupted trap handler then double-faults on its own next
instruction (`csrr t0,mstatus` at `0x800000e0`, replaced by a stray return
address `0x8000016c` interpreted as an instruction), producing an infinite
re-entry loop into `mtvec` - explaining every single fault signature seen
during the earlier (wrong) 4-hart-race investigation: `ret`-to-0x0 in
`HSS_Boot_PMPSetupHandler` (a corrupted return address landing on the
already-mangled handler), the uniform misaligned-PC illegal-instruction
loop on all U54s (all of them hit the same clobbered handler), and the
"trap-frame-shaped data spreading across memory" Agent 2 found (that *was*
the corruption in progress, correctly identified as real, just not yet
attributed to its actual source).

Confirmed live via QMP (`xp /16xb 0x800000d8`, non-intrusive, guest left
running): the ELF's real instruction bytes (`73 12 02 34` / `23 34 52 04`
for the first two instructions) were intact, but bytes at `0x800000e0`
onward read `6c 01 00 80 00 00 00 00` - i.e. the literal value
`0x8000016c` sitting where `csrr t0,mstatus` (`300022f3`) should be. This
directly proves memory overwrite, not a CPU/register-level bug.

### The fix

Relocate Zephyr's link address away from the HSS's `l2zerodevice` range
(`0x80000000`-`0x81000000`) using a devicetree overlay, rather than moving
the HSS (which is already proven-working for the bare-metal path and
shouldn't be touched):

```
&sram1 {
    reg = <0x81000000 0x800000>;
};
```
(`/tmp/relocate_sram.overlay` on the server; `0x81000000 + 0x800000 =
0x81800000`, still well inside the 32MB `ddr` region `0x80000000`-
`0x82000000`, so no linker-script change to the HSS's own memory map was
needed either.)

Rebuilt Zephyr with this overlay plus the existing SMP fix (see below):
```
cmake -B /tmp/zephyr_relocated_build -S <zephyr>/samples/philosophers -GNinja \
  -DBOARD=mpfs_icicle/polarfire/smp \
  -DPython3_EXECUTABLE=/tmp/zephyr-venv-new/bin/python3 \
  -DEXTRA_CONF_FILE=/tmp/altpath_4cpu.conf \
  -DDTC_OVERLAY_FILE=/tmp/relocate_sram.overlay
ninja -C /tmp/zephyr_relocated_build
```
`readelf -h` on the resulting ELF confirms `Entry point address:
0x81000000`. The HSS-payload-generator YAML's `hart-entry-points` and
`exec-addr` were updated to `0x81000000` to match (the YAML's own
`exec-addr` value is actually ignored/overridden by the real ELF entry
point when the payload is a genuine ELF file - `hss-payload-generator`
prints a `NOTICE: ... ignoring >>exec-addr=...<<< as payload is an ELF
file` - so what really matters is the ELF's own linked entry point, which
is why the devicetree overlay, not just a YAML edit, was the actual fix).

**Verified working**, single-hart first (`/tmp/zephyr_payload_relocated.yaml`
-> `/tmp/zephyr_sd_relocated.img`):
```
[SetupPMPComplete] -> [ZeroInit] -> [Download] -> [OpenSBIInit] -> [Wait] -> [Complete]
u54 State Change: [Running] [Idle] [Idle] [Idle]
```
Then all four harts together (`/tmp/zephyr_payload_relocated4.yaml`, same
`secondary-hart:` pattern as bug #3's fix, all four with
`skip-opensbi: true`) -> `/tmp/zephyr_sd_relocated4.img`:
```
u54 State Change: [Running] [Running] [Running] [Running]
```
Stable for 30+ real seconds post-boot with no crash, no regression, CPU
usage dropped from the ~400% busy-fault-loop seen during the stall to
~108% (consistent with harts actually idling/scheduling in Zephyr, not
spinning on a fault).

### Note: SMP-capability fix for the Zephyr ELF (separate, already folded in above)

Found during the investigation below: the Zephyr ELF used for every run
before this fix was never actually built with SMP support -
`samples/philosophers/prj.conf` sets `CONFIG_MP_MAX_NUM_CPUS=1`, silently
overriding the board's own `mpfs_icicle_smp_defconfig`
(`CONFIG_MP_MAX_NUM_CPUS=4`). `z_smp_init` did nothing and there was no
`arch_cpu_start` symbol in the binary at all - that ELF could never have
run as real SMP even with a successful HSS boot. Fixed with an extra
Kconfig fragment:
```
# /tmp/altpath_4cpu.conf
CONFIG_MP_MAX_NUM_CPUS=4
CONFIG_MP_NUM_CPUS=4
```
passed via `-DEXTRA_CONF_FILE=/tmp/altpath_4cpu.conf` (already included in
the relocated build above). Disassembly confirms real SMP wakeup code now
exists: `__initialize` branches on `mhartid==1` for the primary core vs.
`boot_secondary_core` for the others, which busy-polls a
`riscv_cpu_wake_flag` (not a CLINT MSIP interrupt, as originally guessed -
functionally equivalent for a hart parked in M-mode at the entry address).

### Dead end, for the record: the "4-hart concurrency race" theory was wrong

Before the real cause above was found, boot reaching `[SetupPMPComplete] ->
[ZeroInit]` for all four U54s and then stalling was mis-framed as a
race/reentrancy bug specific to having all four harts share
`skip-opensbi`. This section is kept because the investigation trail (and
the tooling notes about GDB perturbing timing) is still useful, but **the
underlying theory it was chasing was disproven** - keep that in mind
reading it.

With all three fixes above applied, boot reliably reaches
`[SetupPMPComplete] -> [ZeroInit]` for all four U54s and then stalls. Across
multiple investigation passes (including two independent fresh subagent
investigations with no prior context bias), this turned out to be
**timing-sensitive**: attaching GDB (breakpoints, `interrupt`, single-step)
measurably changes the boot's timing and produces a *different* failure (an
IPI-ACK timeout in `SetupPMPComplete -> Error`) than what happens
un-observed. A non-intrusive instruction trace (QEMU's native `-d exec`,
confirmed to preserve the same stall point as an uninstrumented run) was
used instead, and captured two different concrete fault signatures across
two independent runs:

- Run A: hart U54_3 executes a `ret` that lands on PC=0x0 - traced to
  `HSS_Boot_PMPSetupHandler` (`hss_boot_service.c`), where the `ra` value
  saved to the stack at function entry had been zeroed out by the time the
  epilogue reloaded it.
- Run B: all four U54s loop on an illegal-instruction trap at a
  **misaligned** PC (`0x800000da`, two bytes into `_trap_handler`'s first
  4-byte instruction) - not a NULL jump at all. The E51 separately faulted
  at an address that resolves exactly to `scratches[1]`, i.e. the base of
  OpenSBI's per-hart scratch struct for hart 1 (`SBI_SCRATCH_SIZE`-aligned),
  not `.text` and not literal 0x0.

An earlier read of `mepc=0x48` (from a GDB session, now known to have
perturbed timing) is **not reliable** and should not be treated as the real
fault address - it doesn't reproduce under the non-intrusive trace.

**Working theory** (not yet confirmed): a real race/reentrancy bug in the
U54 trap-handling path (`crt.S`'s `_trap_handler` + `HSS_U54_HandleIPI` +
per-message IPI handlers like `HSS_Boot_PMPSetupHandler`) when all four
harts are hammering the E51 with PMP-setup IPI requests concurrently under
`skip-opensbi`, in a code path Microchip's own upstream usage never
exercises this way (their own example config only ever marks a *minority* of
harts skip-opensbi, e.g. one bare-metal hart alongside a U-Boot/Linux
majority - never all four sharing one M-mode image). The exact corruption
mechanism (stack `ra` clobber vs. scratch-table corruption vs. misaligned
PC) has not been pinned down to one deterministic cause; it may be two
different symptoms of the same underlying overlap, or two separate bugs.

An earlier attempt to fix this (guarding `mpfs_domains_deregister_hart()` in
`register_harts()` so it's skipped when the whole boot set shares
skip-opensbi, not just the current peer) was applied and confirmed **inert**
- traced to never actually executing the deregister branch in this config at
all (the guard condition made it unreachable), so it neither helped nor
hurt. It's still in the server's working tree
(`/tmp/template-test-build/hss-src/hss/services/boot/hss_boot_service.c`,
marked with `/* FIM: ... */` comments) but should not be assumed to be part
of a real fix.

### Three parallel investigations (2026-09-13) - the 4-hart-race theory was wrong

Three fresh subagents investigated this in parallel, each with a different
angle. Their combined result overturns the working theory above.

**Agent 1 (trap re-entrancy)** - checked whether the U54 trap handler
(`crt.S`) can be interrupted mid-handling, corrupting the stack. **Discarded
with concrete evidence**: RISC-V hardware clears `mstatus.MIE` on trap entry
automatically; `crt.S` never re-enables it mid-trap (only at one-time boot
setup, before `mtvec` is even installed); `mstatus` is saved/restored
verbatim around the trap body; `SBI_TRAP_REGS_SIZE` (280 bytes) is only the
assembly prologue's register-save area, not a budget the C call chain has to
fit inside (the C stack grows further down, unaffected); the E51 never
sends a second PMP-setup IPI to a hart with one already in flight
(`msgIndex` gate), and a stray duplicate would be a no-op anyway
(`pmpSetupFlag` short-circuit). No plausible nested-trap mechanism found.

**Agent 2 (OpenSBI scratch table)** - checked whether `hartid_to_scratch_table[]`
is ever populated, since `sbi_init()` (the only code that populates it,
inside upstream OpenSBI's `sbi_scratch_init()`) is confirmed unreached when
every hart carries skip-opensbi. Live QMP memory reads (non-intrusive, guest
left running) show the table is **not zero** - but negative controls proved
this is not "it got initialized properly": a genuinely unrelated BSS array
(`hw_event_map`) and the following struct (`mtimer_hartid2data`) show the
**identical byte pattern**, continuously, from `scratches[]` through
`.bss` start through the scratch table and beyond - while regions far away
in DDR are genuinely zero (ruling out a QEMU RAM-fill artifact) and `.bss`
is confirmed genuinely zeroed once at boot (`init_memory()` in `crt.S`).
The pattern matches trap-frame save data
(`_trap_handler`'s `REG_S ..., SBI_TRAP_REGS_OFFSET(...)(sp)` writes)
appearing repeatedly at increasing addresses - i.e. **something is actively
writing trap-frame-shaped data across a growing swath of memory** well past
where it should stay contained. This is real evidence of live corruption,
just not yet pinned to a mechanism (Agent 1 ruled out the most obvious one).
Also corrected an earlier misreading: CPU#0 (E51) is *not* crash-looping -
it sits in a clean idle `wfi`/`j -4` spin; the earlier `mepc=0x48`/`mcause=2`
CSR values on it are stale latches from an already-handled trap, exactly as
the investigation doc already flagged as GDB-perturbed/unreliable.

**Agent 3 (alternative boot paths) - the finding that changes the picture.**
Tested booting with **only u54_1 declared** (`hart-entry-points` containing
just u54_1, no `secondary-hart:` lines at all for u54_2/3/4, so those three
harts have `entryPoint==0` and the HSS's own boot-service code skips them
entirely - confirmed via `boot_wait_handler`/`boot_download_chunks_handler`
inspection - meaning **zero possibility of any multi-hart IPI fan-out,
concurrency, or race**). Config: `/tmp/zephyr_payload_altpath.yaml` ->
`/tmp/zephyr_payload_altpath.bin` -> `/tmp/zephyr_sd_altpath.img`. **The
stall reproduced identically at the same `[SetupPMPComplete] ->
[ZeroInit]` point, with a single hart, confirmed over a 200-second real-time
window.** This directly falsifies the "4-way concurrent race" hypothesis
the rest of this investigation (including the original deregister-hart fix
attempt, and Agents 1 and 2's framing) was built on. Whatever hangs at
`ZeroInit` does not require hart-count concurrency - it reproduces with
N=1.

Agent 3 also found, independently, a **real, separate, already-fixed bug**:
the Zephyr ELF used for every run so far (`/tmp/zephyr_smp_build/zephyr/zephyr.elf`)
was never actually built with SMP support - `samples/philosophers/prj.conf`
sets `CONFIG_MP_MAX_NUM_CPUS=1`, silently overriding the board's own
`mpfs_icicle_smp_defconfig` (`CONFIG_MP_MAX_NUM_CPUS=4`). `z_smp_init` did
nothing, and there was no `arch_cpu_start` symbol in the binary at all - this
ELF could never have run as SMP even if the HSS boot succeeded. Fixed by
adding an explicit Kconfig fragment (`/tmp/altpath_4cpu.conf`:
`CONFIG_MP_MAX_NUM_CPUS=4`) and rebuilding
(`/tmp/zephyr_altpath_build/`, ELF at `/tmp/zephyr_altpath_4cpu.elf`).
Disassembly confirms real SMP wakeup code now exists (`__initialize`
branches on `mhartid==1` for primary vs. `boot_secondary_core`, which polls a
`riscv_cpu_wake_flag` rather than waiting on a CLINT MSIP interrupt as
originally guessed - functionally equivalent for a hart parked at
`0x80000000` in M-mode). This SMP-capable ELF (rebuilt again with the SRAM
relocation, see bug #4 above) is the one that actually reached `Running` on
all four harts.

### Tooling notes worth keeping

- `-d exec -D <file>` is a viable non-intrusive tracing method on this QEMU
  build (~100MB/s across 5 vCPUs - must be time-boxed to a couple of real
  seconds around a known stall point or it fills disk). The
  `libexeclog.so` TCG plugin also works and gives register-level detail,
  but even lightly scoped it changed timing enough to turn a crash into a
  silent hang - useful for exploring an *already-known* hang window, not
  for catching an original fault event live.
- GDB (breakpoints/interrupt/step) reliably perturbs this boot's timing
  enough to produce different failures than the un-observed run - avoid it
  for observing a stall/crash in progress. Plain QMP (`info registers`,
  `xp` for memory reads) with the guest left running is non-intrusive and
  was what actually found bug #4 above - it doesn't pause the guest the
  way GDB's `interrupt` does.
- When a `jalr`/`ret` return address (e.g. `0x8000016c`, a completely
  unremarkable-looking code address) shows up somewhere it has no business
  being (like overwriting a neighboring instruction), suspect memory
  corruption from an unrelated DMA/copy operation before suspecting a
  CPU-level bug - check what else might be writing through that address
  range before chasing register-level theories.

## Confirmed: Zephyr's console output (bug #5, really a QEMU CLI wiring gap)

**Resolved.** Zephyr's console output is real and was never actually
missing - it was landing on a UART that this session's QEMU invocation
never connected to anything visible.

### Root cause

The `mpfs_icicle_smp` board variant (as opposed to the plain, non-SMP
`mpfs_icicle` board) declares a **different console UART** in its own
board-level devicetree:

```
# boards/microchip/mpfs_icicle/mpfs_icicle_smp.dts
chosen {
    zephyr,console = &uart1;   // NOT &uart0
};
```

(confirmed by reading the *generated* `zephyr.dts` in the build output,
not just the source board files - `grep 'zephyr,console' /tmp/zephyr_hello_build/zephyr/zephyr.dts`
-> `zephyr,console = &uart1;`). This differs from the base `mpfs_icicle.dts`
(non-SMP board, `zephyr,console = &uart0`) - an easy trap if you only check
the non-SMP board file, which was the initial mistake here. This makes
architectural sense: on real hardware, `uart0`/MMUART0 is the E51/HSS's own
debug console, and `uart1`/MMUART1 is reserved for the application running
on the U54 cluster, so the two don't fight over the same physical port.

`uart1` is MMUART1 at `0x20100000` (`dts/riscv/microchip/mpfs.dtsi`),
wired in QEMU's board model (`hw/riscv/microchip_pfsoc.c`) to
`serial_hd(1)`. **`-nographic` only connects `serial_hd(0)` to stdio** -
`serial_hd(1)` has no backend at all unless a second `-chardev`/`-serial`
is explicitly added on the command line. Every boot command used earlier
in this investigation (including the one that produced the verified
`[Running] [Running] [Running] [Running]` state change) only ever
specified `-nographic` with no additional serial wiring - so Zephyr's
`printk` calls were genuinely executing and genuinely reaching the UART
hardware (confirmed via QMP: `LSR` at `0x20100014` read `0x60`, i.e. "TX
empty, nothing pending" - consistent with successful transmission, not a
stuck/blocked UART), they just had nowhere QEMU-visible to go.

This was **not obvious from the boot's behavior alone**: a first (invalid)
test used a `hello_world` build compiled *without* SMP config, targeting a
single hart - that build's `arch_cpu_start()` looped forever waiting for
secondary harts to report in via `riscv_cpu_boot_flag`/`riscv_cpu_wake_flag`
(the board's own inherited `CONFIG_SMP=y`/`CONFIG_MP_MAX_NUM_CPUS=4` from
`mpfs_icicle_smp_defconfig` meant even a "single-hart" build still expected
SMP wakeup), so it never reached `main()`/`printk` at all - a real,
separate near-miss that had to be ruled out (confirmed via QMP: PC stuck at
a fixed address inside `arch_cpu_start`'s polling loop) before the actual
UART-wiring explanation was found using the real 4-hart boot.

### The fix (a QEMU CLI addition, no source/config changes needed)

```bash
qemu-system-riscv64 -M microchip-icicle-kit -smp 5 -m 2G -bios none -nographic \
  -chardev file,id=uart1out,path=/tmp/uart1_output.log \
  -serial mon:stdio -serial chardev:uart1out \
  -device loader,file=<hss.elf> \
  -drive if=sd,file=<gpt.img>,format=raw \
  -device loader,addr=0x80000000,cpu-num=0 \
  -device loader,addr=0x80000000,cpu-num=1 \
  -device loader,addr=0x80000000,cpu-num=2 \
  -device loader,addr=0x80000000,cpu-num=3 \
  -device loader,addr=0x80000000,cpu-num=4
```

Two `-serial` arguments are required, in order (QEMU assigns them to
`serial_hd(0)`, `serial_hd(1)`, ... in command-line order): the first
(`mon:stdio`, preserving `-nographic`'s usual monitor/serial stdio
multiplexing so the HSS's own console still works exactly as before) goes
to MMUART0/the HSS console; the second (`chardev:uart1out`, backed by a
plain file chardev here, though a second `mon:stdio`-style pty or a real
second terminal would work too - QEMU refuses two `stdio` backends at once,
hence the file) goes to MMUART1/Zephyr's actual console. Using `-serial
stdio` twice fails outright: `qemu-system-riscv64: -serial stdio: cannot
use stdio by multiple character devices`.

### Verified output (both samples)

`hello_world` (single print, no SMP demo needed to confirm the wiring is
correct) - `/tmp/uart1_output.log` after boot:
```
[0.509217] Address to execute is 81000000
*** Booting Zephyr OS build d1978d9a35e3 ***
Hello World! mpfs_icicle/polarfire/smp
```
(Note the stray `[0.509217] Address to execute is 81000000` HSS debug line
also appearing here rather than the main HSS console - a minor console-
routing detail of the underlying chardev multiplexing, not something that
affects correctness.)

`philosophers` (the real SMP payload from bug #4's fix,
`/tmp/zephyr_sd_relocated4.img`) - confirmed genuine multi-thread SMP
activity across all four U54s, six philosopher threads
(`Philosopher 0` through `Philosopher 5`) independently cycling through
`THINKING`/`HOLDING ONE FORK`/`EATING`/`STARVING`/`DROPPED ONE FORK` states
with real, varying timing (`[ 25 ms ]` through `[ 775 ms ]` observed) -
this is the actual dining-philosophers synchronization demo running for
real, not a static/hung display. First several lines:
```
[0.280333] Address to execute is 81000000
*** Booting Zephyr OS build d1978d9a35e3 ***
[2J[15;1HDemo Description
----------------
An implementation of a solution to the Dining Philosophers
problem (a classic multi-thread synchronization problem).
This particular implementation demonstrates the usage of multiple
preemptible and cooperative threads of differing priorities, as
well as dynamic mutexes and thread sleeping.
[5;1H[6;1H[4;1H[3;1HPhilosopher 4 [C:-1] Philosopher 3 [P: 0]        STARVING              STARVING
...
```
(`[2J`, `[15;1H` etc. are raw ANSI cursor-positioning escape codes the
sample uses to redraw the philosopher table in place - expected, not
corruption; a real terminal renders these as a live-updating table instead
of literal text.)

## What's next for the template

- Promote this recipe into `tools/`/`hss/`/`configs/` proper: the relocated
  Zephyr build command, the `relocate_sram.overlay` +
  `altpath_4cpu.conf` Kconfig fragment, the `secondary-hart:`-based YAML
  pattern for sharing `skip-opensbi` across all four harts, the
  `make_gpt_image.py` GPT builder, and the two-`-serial` QEMU invocation
  needed to see Zephyr's own console.
- Consider whether the SRAM relocation should become the template's
  default `exec-addr` for any future M-mode payload sharing this HSS
  build, to avoid the same class of bug recurring for a different
  bare-metal/RTOS payload.
- Consider whether the template's run scripts should default to wiring
  both UARTs (as in the fix above) rather than leaving Zephyr's console
  silent by default - a future user debugging their own payload will hit
  the same "boot succeeds but I see nothing" confusion otherwise.

## Server-side files (not in this repo, not committed anywhere)

All under `/tmp` on `<user>@<server>`. **The working end-to-end recipe**
(SMP + relocated, all 4 harts, confirmed reaching `Running`):

- `relocate_sram.overlay` - the devicetree overlay that moves Zephyr's link
  address to `0x81000000` (bug #4's actual fix).
- `altpath_4cpu.conf` - `CONFIG_MP_MAX_NUM_CPUS=4` Kconfig fragment (real
  SMP support fix, independent of bug #4 but needed together for a real
  multi-core boot).
- `zephyr_relocated_build/` - the Zephyr build directory combining both of
  the above (`cmake -DEXTRA_CONF_FILE=altpath_4cpu.conf
  -DDTC_OVERLAY_FILE=relocate_sram.overlay`); ELF at
  `zephyr_relocated_build/zephyr/zephyr.elf`, entry point `0x81000000`.
- `zephyr_payload_relocated4.yaml` -> `zephyr_payload_relocated4.bin` ->
  `zephyr_sd_relocated4.img` - the 4-hart HSS boot image / GPT disk image
  built from the relocated+SMP ELF, with `secondary-hart:` lines for
  u54_2/3/4 (bug #3's fix) and `skip-opensbi: true` on all four. **This is
  the image that reaches `[Running] [Running] [Running] [Running]`.**
- `zephyr_payload_relocated.yaml` -> `zephyr_sd_relocated.img` - the
  single-hart version of the same fix (u54_1 only), useful for isolating
  future single-hart issues without SMP fan-out.
- `template-test-build/hss-src/hss/` - the patched HSS source tree (bugs #1
  N/A here/#2/#3 fixes plus the inert deregister-guard attempt, which is
  harmless but not part of the real fix - see "dead end" section).
- `template-test-build/hss-l2scratch-deregfix.elf` - current HSS build
  (bugs #2/#3 fixes baked in; bug #4's fix lives entirely in the *Zephyr*
  build/config, not the HSS, so this ELF is unchanged by it and is the one
  used in the final successful boot).
- `make_gpt_image.py` - the from-scratch GPT builder (also saved to this
  session's scratchpad; worth promoting into `tools/`).

Superseded/no-longer-needed (kept on the server for now, not worth deleting
but don't build on top of them):
- `zephyr_payload_v3.yaml`/`.bin`/`zephyr_sd_v3.img` - 4-hart image at the
  wrong (`0x80000000`) address; this is what stalled at `ZeroInit`.
- `zephyr_payload_altpath.yaml`/`.bin`/`zephyr_sd_altpath.img` - single-hart
  reproduction of the same wrong-address stall (Agent 3's key finding, still
  historically useful, but `zephyr_sd_relocated.img` is its fixed
  successor).
- `zephyr_altpath_build/`, `zephyr_altpath_4cpu.elf` - the SMP-fixed but
  *not* address-relocated Zephyr build; superseded by
  `zephyr_relocated_build/`.
- `zephyr_smp_build/zephyr/zephyr.elf` - the original Zephyr build, not
  SMP-capable (`CONFIG_MP_MAX_NUM_CPUS=1`) and not relocated.

None of this has been pushed to any git remote (explicit instruction this
session: no push over the weekend).

## Appendix: exact reproduction evidence for the successful 4-hart boot

Everything in this section is copy-pasted verbatim from the actual
verification run (2026-09-13, server `<user>@<server>`), kept in full
so the successful boot can be independently re-verified or re-derived
without re-running the investigation.

### Exact file contents used

`/tmp/relocate_sram.overlay` (the actual bug #4 fix):
```
&sram1 {
    reg = <0x81000000 0x800000>;
};
```

`/tmp/altpath_4cpu.conf` (SMP-capability fix, from Agent 3):
```
CONFIG_MP_MAX_NUM_CPUS=4
CONFIG_MP_NUM_CPUS=4
```

`/tmp/zephyr_payload_relocated4.yaml` (the HSS boot-image config that
produced the successful boot):
```yaml
set-name: 'FIM-Zephyr-Relocated-SMP'
hart-entry-points: {u54_1: '0x81000000', u54_2: '0x81000000', u54_3: '0x81000000', u54_4: '0x81000000'}
payloads:
  /tmp/zephyr_relocated_build/zephyr/zephyr.elf: {exec-addr: '0x81000000', owner-hart: u54_1, secondary-hart: u54_2, secondary-hart: u54_3, secondary-hart: u54_4, priv-mode: prv_m, skip-opensbi: true}
```

### Exact build commands (Zephyr)

```bash
export ZEPHYR_TOOLCHAIN_VARIANT=zephyr
export ZEPHYR_SDK_INSTALL_DIR=~/zephyr-sdk-0.16.8
export ZEPHYR_BASE=~/zephyr-fim/zephyr
export PATH=/tmp/zephyr-venv-new/bin:$PATH
rm -rf /tmp/zephyr_relocated_build
cmake -B /tmp/zephyr_relocated_build -S ~/zephyr-fim/zephyr/samples/philosophers -GNinja \
  -DBOARD=mpfs_icicle/polarfire/smp \
  -DPython3_EXECUTABLE=/tmp/zephyr-venv-new/bin/python3 \
  -DEXTRA_CONF_FILE=/tmp/altpath_4cpu.conf \
  -DDTC_OVERLAY_FILE=/tmp/relocate_sram.overlay
ninja -C /tmp/zephyr_relocated_build
```
Build succeeded cleanly, one (expected, harmless) warning:
`-- Could NOT find Dtc (missing: DTC)` (pre-existing on this server across
the whole session, does not block the build - device tree is still
generated from the checked-in `.dts`), plus a Kconfig dependency warning
(`DEBUG_THREAD_INFO` assigned 'y' but unsatisfied since `!SMP`) that is
cosmetic and does not affect the resulting binary's correctness (confirmed
by the boot succeeding). Final ninja output:
```
Memory region         Used Size  Region Size  %age Used
             RAM:       52642 B         8 MB      0.63%
        IDT_LIST:          0 GB         2 KB      0.00%
Generating files from /tmp/zephyr_relocated_build/zephyr/zephyr.elf for board: mpfs_icicle
```
Entry point verification:
```
$ riscv-none-elf-readelf -h /tmp/zephyr_relocated_build/zephyr/zephyr.elf | grep -i entry
  Entry point address:               0x81000000
```

### Exact boot-image and disk-image generation commands

```bash
/tmp/template-test-build/hss-src/hss/tools/hss-payload-generator/hss-payload-generator \
  -c /tmp/zephyr_payload_relocated4.yaml /tmp/zephyr_payload_relocated4.bin
python3 /tmp/make_gpt_image.py /tmp/zephyr_payload_relocated4.bin /tmp/zephyr_sd_relocated4.img
```
Output:
```
NOTICE: /tmp/zephyr_relocated_build/zephyr/zephyr.elf: ignoring >>exec-addr=0x81000000<< as payload is an ELF file
Hart Software Service formatted boot image generator v0.99.53
Set-name is >>FIM-Zephyr-Relocated-SMP<<
Output filename is >>/tmp/zephyr_payload_relocated4.bin<<
wrote /tmp/zephyr_sd_relocated4.img: 4294967296 bytes, boot partition at LBA 2048 (1048576 bytes), boot image 23664 bytes
```

### Exact QEMU boot command used for the successful run

```bash
~/xuantie/qemu/build/qemu-system-riscv64 \
  -M microchip-icicle-kit -smp 5 -m 2G -bios none -nographic \
  -device loader,file=/tmp/template-test-build/hss-l2scratch-deregfix.elf \
  -drive if=sd,file=/tmp/zephyr_sd_relocated4.img,format=raw \
  -device loader,addr=0x80000000,cpu-num=0 \
  -device loader,addr=0x80000000,cpu-num=1 \
  -device loader,addr=0x80000000,cpu-num=2 \
  -device loader,addr=0x80000000,cpu-num=3 \
  -device loader,addr=0x80000000,cpu-num=4
```
Note the `-device loader,addr=0x80000000` reset-vector arguments are
**unchanged** from every earlier attempt - they only set where each U54
sits in `wfi` executing the HSS's own reset code, not where Zephyr itself
loads. Zephyr's actual load address (`0x81000000`) is carried entirely
inside the `HSS_BootImage` (`hart-entry-points`/the ELF's own linked entry
point) and applied later, via the HSS's `IPI_MSG_GOTO`/`sbi_hart_switch_mode`
mechanism, not via this QEMU CLI argument.

### Exact checksums of the artifacts that produced the successful boot

```
bee7215a5f8b8cecc9eb7c281ac8cfad  /tmp/zephyr_relocated_build/zephyr/zephyr.elf
f6c7c5e12827e9af93de2ceb68e2bc24  /tmp/zephyr_payload_relocated4.bin
f1c49d842f3d88fd968922ee644a318a  /tmp/zephyr_sd_relocated4.img
858d0226564134c2e0062adf04502fa2  /tmp/template-test-build/hss-l2scratch-deregfix.elf
```
If any of these files are touched/rebuilt later, re-verify against these
hashes before assuming a "known working" state still holds.

### Full raw HSS boot log (verbatim, ANSI color codes included)

This is the complete, unedited console output from the successful run
(`/tmp/relocated4_boot.log` on the server), from the ASCII-art HSS banner
through the run being manually terminated (`kill`, hence the trailing
`terminating on signal 15` line - the boot itself did not crash or exit on
its own; it was still healthy and stable when stopped):

```
[0.37437] wdog_service monitoring [u54_1] [u54_2] [u54_3] [u54_4]
[0.43896] beu_service :: [init] -> [monitoring]
[0.45430] Initializing Mi-V IHC V2
[0.46381] HSS_IHCInit() returned 0
[0.47846] u54 State Change: [Idle] [Idle] [Idle] [Idle]
[0.49609] loop 1 took 15973940 ticks (max 15973940 ticks)
[0.52535] Initializing IPI Queues (3304 bytes @ 80037380)...

[ASCII-art PolarFire logo omitted here for readability - present unmodified in /tmp/relocated4_boot.log]

[0.140085] loop 3 took 170910078 ticks (max 170910078 ticks)
[0.141328] Initializing PMPs
[0.147618] PolarFire(R) SoC Hart Software Services (HSS) - version 0.99.53-unknown
MPFS HAL version 2.3.110 / DDR Driver version 0.4.035 / Mi-V IHC version 2.0.64 / BOARD=mpfs-icicle-kit
(c) Copyright 2017-2025 Microchip FPGA Embedded Systems Solutions.

incorporating OpenSBI - version 1.2
(c) Copyright 2019-2022 Western Digital Corporation.

[0.152516] Build ID: da1d952be7dff4864388bed55924783ea97d3b8a
[0.154127] Built with the following tools:
 - riscv-none-elf-gcc (xPack GNU RISC-V Embedded GCC x86_64) 12.1.0
 - GNU ld (xPack GNU RISC-V Embedded GCC x86_64) 2.38

[0.158393] Couldn't read Serial Number
[0.159314] Device_Serial_Number_Init() returned 0
[0.160384] Segment Configuration:
        Cached: SEG0_0: offset 0x0080000000, physical DDR 0x00000000
        Cached: SEG0_1: offset 0x1000000000, physical DDR 0x00000000
    Non-cached: SEG1_2: offset 0x00c0000000, physical DDR 0x00000000
    Non-cached: SEG1_3: offset 0x1400000000, physical DDR 0x00000000
Non-cached WCB: SEG1_4: offset 0x00d0000000, physical DDR 0x00000000
Non-cached WCB: SEG1_5: offset 0x1800000000, physical DDR 0x00000000
[0.167413] L2 Cache Configuration:
    L2-Scratchpad:  1 way  (128 KiB)
         L2-Cache:  0 ways (0 KiB)
           L2-LIM: 15 ways (1920 KiB)
[0.171056] Couldn't read Design Information
[0.172032] Design_Version_Info_Init() returned 0
[0.173037] Please ensure that jumpers J34/J43 are correct for 1.8V MMC voltage...
[0.174558] startup_service :: [init] -> [boot]
[0.175501] ipi_poll_service :: [Init] -> [Monitoring]
[0.176691] Initializing Boot Image ...
[0.177632] Trying to get boot image via MMC ...
[0.179301] Attempting to select SDCARD ... Passed
[0.217978] Preparing to copy from MMC ...
[0.224851] Validated GPT Header ...
[0.276135] Validated GPT Partition Entries ...
[0.278732] Boot Partition found at index 0
[0.280488] Attempting to read image header (1632 bytes) ...
[0.284156] Copying 23664 bytes to 0x103fc00000
[0.299011] MMC: Boot Image registered ...
[0.301082] Boot image set name: "FIM-Zephyr-Relocated-SMP"
[0.303405] startup_service :: [boot] -> [idle]
[0.304249] loop 12 took 257700204 ticks (max 257700204 ticks)
[0.306218] boot_service(u54_1):: BOOT_FLAG_SKIP_OPENSBI found
[0.307449] boot_service(u54_1) :: [Init] -> [SetupPMP]
[0.308398] boot_service(u54_2):: BOOT_FLAG_SKIP_OPENSBI found
[0.309422] boot_service(u54_2) :: [Init] -> [SetupPMP]
[0.310364] boot_service(u54_3):: BOOT_FLAG_SKIP_OPENSBI found
[0.311382] boot_service(u54_3) :: [Init] -> [SetupPMP]
[0.312324] boot_service(u54_4):: BOOT_FLAG_SKIP_OPENSBI found
[0.313345] boot_service(u54_4) :: [Init] -> [SetupPMP]
[0.314398] healthmon_service :: [init] -> [monitoring]
[0.317899] boot_service(u54_1) :: [SetupPMP] -> [SetupPMPComplete]
[0.319616] boot_service(u54_2) :: [SetupPMP] -> [SetupPMPComplete]
[0.320994] boot_service(u54_3) :: [SetupPMP] -> [SetupPMPComplete]
[0.322444] boot_service(u54_4) :: [SetupPMP] -> [SetupPMPComplete]
[0.324264] u54 State Change: [Booting] [Booting] [Booting] [Booting]
[0.331995] boot_service(u54_1) :: [SetupPMPComplete] -> [ZeroInit]
[0.333423] boot_service(u54_2) :: [SetupPMPComplete] -> [ZeroInit]
[0.335529] boot_service(u54_3) :: [SetupPMPComplete] -> [ZeroInit]
[0.337976] boot_service(u54_4) :: [SetupPMPComplete] -> [ZeroInit]
[0.346093] boot_service(u54_1) :: [ZeroInit] -> [Download]
[0.348237] boot_service(u54_2) :: [ZeroInit] -> [Download]
[0.350416] boot_service(u54_3) :: [ZeroInit] -> [Download]
[0.352568] boot_service(u54_4) :: [ZeroInit] -> [Download]
[0.355213] boot_service(u54_1)::Processing boot image: "/tmp/zephyr_relocated_build/zephyr/zephyr.elf"
[0.359855] boot_service(u54_2) :: [Download] -> [Complete]
[0.361963] boot_service(u54_3) :: [Download] -> [Complete]
[0.364063] boot_service(u54_4) :: [Download] -> [Complete]
[0.412377] boot_service(u54_1) :: [Download] -> [OpenSBIInit]
[0.419464] boot_service(u54_1) :: [OpenSBIInit] -> [Wait]
[0.426411] boot_service(u54_1) :: [Wait] -> [Complete]
[0.427652] u54 State Change: [Running] [Running] [Running] [Running]
[0.430010] boot_service(u54_1) :: [Complete] -> [Idle]
[0.431115] boot_service(u54_2) :: [Complete] -> [Idle]
[0.432222] boot_service(u54_3) :: [Complete] -> [Idle]
[0.433368] boot_service(u54_4) :: [Complete] -> [Idle]
qemu-system-riscv64: terminating on signal 15 from pid 4068333 (zsh)
```

Timing notes from the log (simulated time, `[seconds]` HSS timestamps, not
wall-clock): u54_2/3/4 (no real chunks to download, `entryPoint` shared
with u54_1 but `numChunks==0` for them individually) reach `[Download] ->
[Complete]` almost instantly (`0.359855`-`0.364063`s). u54_1 (the actual
owner, with 11 real chunks + 3 ZI chunks to process) takes until
`0.412377`s to finish `Download` and start `OpenSBIInit` - consistent with
it being the one doing real work (`skip-opensbi` still routes through
`sbi_hart_switch_mode` for the final mode transition/`mret`, which is why
`OpenSBIInit -> Wait -> Complete` still appears in the log even though the
heavy `sbi_init()` PMU-probing bring-up is skipped; this is expected, not a
regression back to the old full-OpenSBI hang - the whole sequence from
`Download` to `Running` here takes about 15ms of simulated time, nothing
like the multi-second-to-indefinite PMU-probe hang seen in bug #3's
before-fix state).

### Process-level confirmation of stability (not just a log snapshot)

```
$ ssh <user>@<server> "ps -p $(cat /tmp/relocated4_boot.pid) -o pid,%cpu,etime,stat"
    PID %CPU     ELAPSED STAT
4068238  108       00:33 SNl
```
Sampled twice, 12 real seconds apart (`00:21` then `00:33` elapsed), CPU
usage steady at ~108% across all 5 vCPUs combined - down from the ~299-400%
busy-fault-loop CPU usage consistently seen during every prior stalled/
crashing attempt in this investigation (bugs #1-3's intermediate states,
and the pre-bug-4-fix `ZeroInit` stall). Process was still alive, `STAT=SNl`
(sleeping, not zombied/defunct), with no new log lines appearing between
samples - consistent with all four U54s having genuinely reached Zephyr's
own idle/scheduler loop (rather than either crashing or busy-spinning in a
fault), and the HSS itself having gone fully idle after handing off.
Process was terminated manually (`kill`) after confirming this stable
state, not because it crashed or exited on its own.
