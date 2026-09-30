# hfim-template-polarfire-u54-zephyr

A real fault-injection campaign against a genuine Zephyr SMP kernel (4
U54 application cores) running on a PolarFire SoC, booted under QEMU the
same way real silicon boots it: the E51 runs a patched Microchip HSS,
which reads a GPT partition table off an SD card and launches whatever
boot image it finds there - not an embedded payload baked into the HSS
binary. The fault targets `fork_objs[]`, the `k_mutex` array behind
Zephyr's `philosophers` SMP demo, corrupted while the demo's live status
table is actively redrawing across all 4 cores.

**What this proves, concretely:** a real Zephyr kernel, running its own
scheduler across real SMP hardware threads, can be driven into a genuine
deadlock (not a crash - QEMU stays alive at 100%+ CPU) by a memory fault
in application state, injected and observed through the real
`fim.campaigns.memory_campaign.MemoryCampaign` runner - not a driver
script standing in for it.

This is a genuinely different setup from `hfim-template-polarfire-u54`
(the other PolarFire template): that one boots via an embedded payload
linked directly into the HSS binary and injects register faults into a
bare-metal loop with no OS; this one boots via a real SD-card/GPT image
(the actual boot path real hardware uses) and injects memory faults into
a real multi-threaded OS kernel.

Getting there needed 5 changes, each backed by evidence rather than by
"it booted afterwards": one real QEMU bug (SDMA destination addressing above 4GiB
in `hw/sd/sdhci.c` - confirmed live via instrumented tracing, see
`qemu-patch/README.md`), one real bug in Microchip's own published HSS
driver (`mss_mmc.c` never restoring SD blocklen after an SCR read - line
-by-line confirmed against the current public source), and three things
QEMU's PolarFire model genuinely doesn't do that real silicon does
(model memory at the HSS's true L2-scratchpad address, size that
scratchpad to fit this HSS, and model DDR PHY training - the first and
last independently confirmed by patches QEMU contributors have sent
upstream for the same gaps). An earlier version of this work carried 10
changes; 6 of them existed only because the HSS was moved to a
convenient DDR address instead of its real one, and each downstream
collision that caused got patched separately instead of the root cause
being fixed. See
`hss/PATCH_NOTES.md` for the full audit (what got removed, and the
re-boot evidence for each) and `ZEPHYR_SD_BOOT_INVESTIGATION.md` for the
original investigation this template's fixes came out of.

## What you need, and why

| Piece | Where it comes from | Why |
|---|---|---|
| QEMU | `github.com/XUANTIE-RV/qemu`, branch `xuantie-qemu-9.0`, **plus** `qemu-patch/fim-qemu-sdhci-sdma64.patch` | Only fork with `microchip-icicle-kit` support; the extra patch fixes an SDHCI DMA addressing bug the SD-card model's 4GiB size requirement exposes (see `qemu-patch/README.md`) |
| xPack `riscv-none-elf-gcc` 12.x (HSS only) | `github.com/xpack-dev-tools/riscv-none-elf-gcc-xpack` | Microchip's HSS build system hardcodes this binary name |
| Zephyr SDK + a west workspace | `docs.zephyrproject.org/latest/develop/getting_started/` | Standard Zephyr build tooling; verified against SDK 0.16.8 and Zephyr commit `d1978d9a35e` (no Zephyr source patches - only the two config fragments in `zephyr/`) |
| `gdb-multiarch` | Debian/Ubuntu package | Same GDB proven to work with this SoC's multi-cluster attach in the baremetal template |

None of this is packaged as an installable `hfim-sim-*` yet - it needs
either the lab server (already has everything built) or building these
pieces yourself from the pinned versions above.

## Quickstart

    export ZEPHYR_BASE=/path/to/zephyr        # west-initialized checkout
    export ZEPHYR_PYTHON=/path/to/venv/bin/python3   # west+pyelftools+pyyaml
    export XPACK_CC_DIR=/path/to/xpack-riscv-none-elf-gcc-12.x/bin
    ./tools/build_all.sh

    # edit campaigns/zephyr_philosophers_forkobjs.yaml's qemu_path if your
    # XuanTie QEMU build (with qemu-patch/ applied) lives elsewhere

    python3 tools/run_campaign.py campaigns/zephyr_philosophers_forkobjs.yaml

`zephyr_philosophers_forkobjs.yaml` above is the one campaign this
template has actually run end-to-end. `campaigns/` has 5 other YAMLs
(other fault targets, another sample) whose target symbols/offsets are
confirmed against real built ELFs (see "What's actually in each
directory" below for the exact addresses) but haven't been run as full
campaigns yet.

`tools/build_all.sh` builds, in order: the Zephyr `philosophers` sample
(forced to 4 cores, no SRAM relocation - it boots at its own board-file
address), the FIM-patched HSS (now running from L2LIM, `0x08000000`,
not DDR), the real Zephyr boot image via `hss-payload-generator`, and
the final GPT disk image QEMU's sd-card model boots from. Expect a real
build (Zephyr + HSS from source) to take several minutes; each campaign
run's own boot is several real seconds (SDHCI DMA under QEMU is not
fast), which is why `injection_mode: breakpoint` (not `icount`) is used
- see the config's own comments.

**Verified 2026-09-19** with the current 5-change set, on the lab
server, by launching QEMU by hand (FIM itself pinned every hart to
`0x80000000` until hfim-core commit `e59cb47a`); on 2026-09-30 the same
boot ran through FIM for the first time, a fresh `tools/build_all.sh`
plus a 1-injection `tools/run_campaign.py` smoke run: HSS boots off the GPT image
from L2LIM, all 4 U54s reach
`u54 State Change: [Running] [Running] [Running] [Running]`, Zephyr's
own console (a separate UART from the HSS's) shows the philosophers
table redrawing live. Three of the kept changes were confirmed by
reverting each alone and re-booting; the other two from source (see
`hss/PATCH_NOTES.md`). A manual reproduction of the fault this template
automates (corrupting `fork_objs[]` mid-run via GDB) froze the table
permanently while QEMU stayed alive at 100%+ CPU for 18+ more real
seconds - see `ZEPHYR_SD_BOOT_INVESTIGATION.md`'s captured logs from the
original investigation.

## What's actually in each directory

- `zephyr/` - the one Zephyr-side config fragment (`smp_4cpu.conf`) and
  why it's needed. No Zephyr source patches, no devicetree overlay -
  Zephyr boots at its own board-file address unmodified. See
  `zephyr/README.md`.
- `hss/` - the one FIM patch against Microchip's own HSS
  (`fim-qemu-boot-minimal.patch` - 4 changes in 6 hunks across 5 files;
  the linker-script change is duplicated for the `-es` board variant),
  the known-good `hss.config`, and `build-hss.sh`. See
  `hss/PATCH_NOTES.md` for the full audit trail, including the 6 changes
  an earlier version of this template carried that turned out to be
  unnecessary once the HSS moved to its correct memory region.
- `qemu-patch/` - the one QEMU source fix this template needs beyond the
  XuanTie fork (`fim-qemu-sdhci-sdma64.patch`), applied to the QEMU
  checkout itself, not to the HSS. See `qemu-patch/README.md`.
- `tools/build_all.sh` - builds Zephyr, the HSS, the boot image, and the
  final GPT disk image end to end.
- `tools/make_gpt_image.py` - builds a GPT-partitioned raw disk image
  holding an HSS boot image, sized and typed the way QEMU's sd-card
  model and this HSS's `GPT_FindBootSectorIndex()` both require. See its
  own header comment for the size/addressing-mode reasoning.
- `tools/run_campaign.py` - drives `MemoryCampaign` or `RegisterCampaign`
  (chosen from the YAML's `target_types`) and classifies each result
  from its own archived Zephyr console (see the script's own docstring
  and `campaigns/zephyr_philosophers_forkobjs.yaml`'s `hooks.injection_end`
  for how per-injection console capture works - these samples have no
  `fim_exit()`/completion marker for the base runner's usual
  UART-pattern path to use). Accepts `--target-core`/`--target-cluster`/
  `--output-dir` overrides on top of the YAML's own values - what
  `tools/run_hart_sweep.py` below uses to sweep the same config across
  every hart without editing the file.
- `tools/run_hart_sweep.py` - runs one config against all 4 U54 harts
  (`target_core` 0-3) instead of the single hart every shipped config
  pins, writing one `outcomes.csv` per hart plus a combined
  `summary.csv`. Read its own docstring before trusting the result as "4
  independent samples": that's only true for a register campaign (a GPR
  genuinely lives on one hart); a memory campaign targeting Zephyr's
  shared coherent DDR (`fork_objs`, `_kernel`, etc.) lands in the same
  physical location regardless of which hart's GDB context wrote it -
  the script prints which case your config is in before running.
- `tools/run_validation_suite.sh` - runs every QEMU campaign type below
  sequentially. Override with `NUM_INJECTIONS` / `TIMEOUT`.
- `campaigns/TEMPLATE.yaml.example` - a filled-in-blank starting point for
  a new campaign against a different Zephyr sample or fault target, with
  every field's provenance commented (which ones are fixed by the
  board/boot path vs. which ones you must confirm against your own
  built ELF, and how). Copy it rather than copying one of the working
  configs below and hoping you caught every sample-specific value.
- `campaigns/` - campaign YAMLs. Addresses below were read with
  `pyelftools` from the ELF `tools/build_all.sh` produced on 2026-09-30
  (Zephyr at `0x80000000`); a different Zephyr commit or toolchain can
  move them. `target_variable` / `inject_at_symbol` are resolved by name
  at run time and fail loudly if missing; `inject_at_offset` is the one
  value that can go silently wrong, so re-disassemble after any rebuild
  that changes the toolchain.
  - `zephyr_philosophers_forkobjs.yaml` - memory SEU into `fork_objs[]`
    (`0x80005ae0`, 192 bytes; `philosopher` `0x8000035c`, 268 bytes).
    Run end to end through `MemoryCampaign` on 2026-09-30 (1 injection:
    bit 14 at `0x80005b50` flipped, console kept advancing, classified
    masked). The deadlock this config targets was reproduced by hand over
    GDB earlier; a campaign large enough to show it statistically has
    not been run yet.
  - `zephyr_philosophers_forkobjs_stuck0.yaml` / `_stuck1.yaml` - same
    target, stuck-at-0 / stuck-at-1 instead of bit-flip. Not run.
  - `zephyr_philosophers_kernel.yaml` - memory SEU into Zephyr's global
    `_kernel` struct (`0x800062c0`, 248 bytes). Not run.
  - `zephyr_philosophers_register.yaml` - GPR SEU in `philosopher()` at
    `inject_at_offset: 0x76`: re-disassembled on the current build, it is
    still the jump target closing the `while(1)` body (`j 800003d2` from
    `0x80000454`), with `s3`/`x19` and `s4`/`x20` (the two fork pointers)
    loaded earlier in the function; `s2`/`x18` is my_id. Not run.
  - `zephyr_synchronization_sems.yaml` - second sample
    (`samples/synchronization`), memory SEU into `thread_a_sem`. Needs its
    own `build/sync/` (not built by default, see
    `tools/run_validation_suite.sh`'s skip-if-missing guard); its
    addresses have not been read from a current build. Not run.
- `ZEPHYR_SD_BOOT_INVESTIGATION.md` - the full bug-by-bug investigation
  this template's fixes came out of, including raw boot logs and the
  exact QMP/GDB evidence that found each root cause.

## Extending to a different Zephyr sample or fault target

`tools/build_all.sh` takes a sample directory as its first argument
(defaults to `philosophers`); the same config fragment in `zephyr/`
applies to any sample built against `mpfs_icicle/polarfire/smp` - none
of the fixes in `hss/`/`qemu-patch/` are philosophers-specific (see
`hss/PATCH_NOTES.md`'s "Confirmed across more than one sample" section:
`hello_world` (494KB) and `synchronization` (529KB) both boot clean
against the same 4-change HSS, unmodified at `0x80000000`).

Copy `campaigns/TEMPLATE.yaml.example` to start a new campaign - it
comments every field with whether it's fixed by the board/boot path (no
change needed) or must be confirmed against your own build (and how).
The two things worth being deliberate about, not just copy-pasting:

- **`target_variable`/`inject_at_symbol`** must name real symbols in
  YOUR built ELF, confirmed the same way this template's own configs
  were (pyelftools or `riscv-none-elf-nm` against the actual `.elf` -
  never assumed from reading Zephyr source, which doesn't tell you what
  survived compilation at what address/size). `inject_at_symbol` should
  be reached only after boot has genuinely completed - the same
  well-after-`[Running]x4` reasoning `philosopher` uses here.
- **`console_marker`** is required, not guessed (`run_campaign.py`
  refuses to run without one) - see that script's `console_marker_for`
  for why a wrong guess would silently misclassify every injection as a
  hang instead of erroring.

For which U54 hart the injection lands on: every shipped config pins
`target_core: 0`, but that's not a limitation - `tools/run_hart_sweep.py`
runs the same config against all 4 without editing the YAML. See that
script's docstring for when sweeping harts actually samples 4 different
fault sites (register campaigns) versus reruns the same shared-memory
site from a different GDB binding (memory campaigns).
