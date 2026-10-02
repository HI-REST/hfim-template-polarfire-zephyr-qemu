# hfim-template-polarfire-u54-zephyr

Fault injection into Zephyr running SMP on the four U54 cores of a
Microchip PolarFire SoC, under QEMU, booted the way the silicon boots:
the E51 runs Microchip's HSS, which reads a GPT partition table off an SD
card and starts the Zephyr image it finds there.

Campaigns run with the standard HFIM CLI:

    hfim run campaigns/zephyr_pi_results.yaml --workers 8

`hfim run` takes the golden reference the first time, then classifies
every injection as masked, sdc, detected, crash or timeout.

The other PolarFire template, `hfim-template-polarfire-u54`, injects into
a bare-metal loop linked into the HSS itself. This one has a real OS
between the fault and the result: a scheduler moving threads across four
cores, shared kernel objects, and a console the program reports on.

## What you need

| Piece | Where | Why |
|---|---|---|
| hfim-core 1.10.1 or later | `hfim update` | firmware boot at the HSS's own entry, per-worker guest console, `compare_lines_matching`, `crash_patterns` |
| QEMU | `github.com/XUANTIE-RV/qemu`, branch `xuantie-qemu-9.0`, plus `qemu-patch/fim-qemu-sdhci-sdma64.patch` | the `microchip-icicle-kit` machine, and a fix for SDHCI DMA above 4 GiB that the SD card exposes (`qemu-patch/README.md`) |
| xPack `riscv-none-elf-gcc` 12.x | `github.com/xpack-dev-tools/riscv-none-elf-gcc-xpack` | the HSS build hardcodes that compiler name |
| Zephyr SDK and a west workspace | `docs.zephyrproject.org` | verified with SDK 0.16.8 and Zephyr `d1978d9a35e`; no Zephyr source changes |

The QEMU is not packaged as an `hfim-sim-*` yet. FIM takes the riscv64
QEMU and gdb from its toolchain configuration (`fim/configs/toolchains.json`,
or `toolchains.remote.json` on Linux). If that QEMU is not the patched
XuanTie build, add `qemu_path:` (and `gdb_path:` if needed) to the
campaigns.

## Build

    export ZEPHYR_BASE=/path/to/zephyr                 # west-initialized
    export ZEPHYR_PYTHON=/path/to/venv/bin/python3     # west, pyelftools, pyyaml
    export XPACK_CC_DIR=/path/to/xpack-riscv-none-elf-gcc-12.x/bin
    ./tools/build_all.sh

With no arguments it builds the two samples the campaigns use,
`samples/arch/smp/pi` into `build/pi/` and `samples/arch/smp/pktqueue`
into `build/pktqueue/`. For each one: Zephyr forced to 4 CPUs
(`zephyr/smp_4cpu.conf`), the patched HSS linked at L2LIM `0x08000000`,
the HSS boot image of that Zephyr ELF, and the GPT image the SD card
boots. `./tools/build_all.sh <sample_dir> <out_dir>` builds any other
sample the same way.

## Campaigns

Both samples end by themselves and print their result, so each run is
compared line by line with the golden. QEMU runs the four U54s in
parallel threads, so runs are not bit-exact reproducible (FIM warns about
this on every multicore campaign); the result lines are, which is what
the classification relies on.

`pi`: 16 threads compute 240 digits of pi across the 4 cores, and main
prints each thread's digits.

| Campaign | Target | Injected at |
|---|---|---|
| `zephyr_pi_results` | `th_buffer`, the 16 results | `main+0x9a`, after every thread has finished and before main prints |
| `zephyr_pi_counter` | `th_counter` | first entry of `test_thread` |
| `zephyr_pi_threads` | `tthread`, the thread objects | first entry of `test_thread` |
| `zephyr_pi_buffer` | `th_buffer` | first entry of `test_thread`, before it is written |
| `zephyr_pi_register` | ra, sp, s0, a0, a1 of U54_1 | first entry of `test_thread` |
| `zephyr_pi_register_harts` | the same, on each U54 in turn (batch) | first entry of `test_thread` |

`pktqueue`: 2 queues of 5000 packet headers processed by 5 threads each,
with a CRC per header. The sample checks itself and prints `RESULT: FAIL`
when it catches a problem, which is the `detected` class.

| Campaign | Target | Injected at |
|---|---|---|
| `zephyr_pktqueue_headers` | the headers | first entry of `test_thread` |
| `zephyr_pktqueue_queues` | the `sender` queues | first entry of `test_thread` |
| `zephyr_pktqueue_mutex` | `sender_queue_mtx` | first entry of `test_thread` |
| `zephyr_pktqueue_register` | GPRs of U54_1 | first entry of `test_thread` |

`main+0x9a` is an offset into the built ELF. Disassemble `main` again
after any rebuild with a different toolchain: it has to be the
`sys_clock_cycle_get_32` call right after `while (th_counter)`.

### What they give (2026-10-02, 100 injections each, `--workers 24`)

| Campaign | masked | sdc | detected | crash | timeout |
|---|---|---|---|---|---|
| `zephyr_pi_results` | | 100 | | | |
| `zephyr_pi_counter` | | | | | 100 |
| `zephyr_pi_threads` | 100 | | | | |
| `zephyr_pi_buffer` | 100 | | | | |
| `zephyr_pi_register` | 30 | 7 | | 39 | 24 |
| `zephyr_pktqueue_headers` | | | 100 | | |
| `zephyr_pktqueue_queues` | 54 | | 8 | | 38 |
| `zephyr_pktqueue_mutex` | 38 | | 5 | | 53 |
| `zephyr_pktqueue_register` | 65 | | | | 35 |

`zephyr_pi_register_harts`, the same register campaign on each U54:

| Hart | masked | sdc | crash | timeout |
|---|---|---|---|---|
| U54_1 | 30 | 7 | 39 | 24 |
| U54_2 | 73 | | 19 | 8 |
| U54_3 | 76 | 1 | 12 | 10 |
| U54_4 | 71 | | 18 | 11 |

U54_1 is the hart stopped at `test_thread`, holding that thread's live
arguments and return address; the other three are somewhere in their
own work when the flip lands, so most of their flips are masked.

`pktqueue_mutex` also had 4 infrastructure failures (boots that never
reached the breakpoint), left out of the counts.

The single-class memory rows follow from where they inject, not from a
fault in the setup:

- `pi_counter` always times out. The workers are cooperative threads
  with a higher priority than main, so all 16 decrements happen before
  main looks at the counter; any value other than 16 never reaches 0.
- `pi_threads` and `pi_buffer` are always masked: at that point the
  flipped bytes are rewritten before anything reads them.
- `pi_results` is always sdc: every byte of the buffers is about to be
  printed.

All memory campaigns inject at one fixed point, so they measure that
point. Rates for the whole run need the injection spread over time.

## Layout

- `campaigns/`: the campaigns above, and `TEMPLATE.yaml.example` for a
  new sample.
- `tools/build_all.sh`: Zephyr, HSS, boot image and SD image.
- `tools/make_gpt_image.py`: the GPT image, sized and typed the way the
  QEMU SD model and the HSS's `GPT_FindBootSectorIndex()` need it.
- `hss/`: one patch against Microchip's HSS, the known-good `hss.config`
  and `build-hss.sh`. `hss/PATCH_NOTES.md` explains each change.
- `qemu-patch/`: the SDHCI fix for the QEMU checkout.
- `zephyr/`: `smp_4cpu.conf`, which keeps 4 CPUs when a sample's own
  `prj.conf` asks for fewer, and why Zephyr's console is MMUART1.
- `board.yaml`: the memory map, from the PolarFire SoC TRM.

## The five changes

The HSS runs from L2LIM at `0x08000000` because QEMU does not model the
L2 scratchpad at `0x0A000000` where it runs on silicon. Getting from
there to a Zephyr boot took five changes, each in `hss/PATCH_NOTES.md`
or `qemu-patch/README.md`:

1. QEMU: SDHCI SDMA used only the low 32 bits of the destination.
2. HSS: `l2zerodevice` placed in L2LIM (both linker scripts).
3. HSS: the L2 scratchpad size assertion, for the L2LIM size.
4. HSS: `EVENT_DDR_TRAINED` raised directly, since QEMU has no DDR PHY.
5. HSS: `mss_mmc.c` restores the block length after reading the SCR.

## A new sample

Copy `campaigns/TEMPLATE.yaml.example`. The sample has to end by itself
and print a line it always prints (`completion_patterns`) and lines that
carry its result (`compare_lines_matching`). Check every symbol and
offset against the built ELF, not the source.
