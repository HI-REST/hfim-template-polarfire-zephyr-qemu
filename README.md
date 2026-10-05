# hfim-template-polarfire-zephyr

Fault injection into Zephyr running SMP on the four U54 cores of a
Microchip PolarFire SoC, under QEMU, booted the way the silicon boots:
the E51 runs Microchip's HSS, which reads a GPT partition table off an SD
card and starts the Zephyr image it finds there.

Campaigns run with the standard HFIM CLI:

    hfim run campaigns/zephyr_pi_buffer.yaml --workers 8

`hfim run` takes the golden reference the first time, then classifies
every injection as masked, sdc, detected, crash or timeout.

The other PolarFire template, `hfim-template-polarfire-u54`, injects into
a bare-metal loop linked into the HSS itself. This one has a real OS
between the fault and the result: a scheduler moving threads across four
cores and shared kernel objects.

## What you need

| Piece | Where | Why |
|---|---|---|
| hfim-core 1.11.3 or later | `hfim update` | firmware boot at the HSS's own entry, a run that ends at `fim_exit` on a machine with no exit device, a per-worker guest console, the hit instance counted in QEMU |
| hfim-sim-qemu 9.2.3, built from its commit `190f608` or later | upstream QEMU with the `microchip-icicle-kit` machine and the SDHCI fix the SD boot needs (`qemu-patch/README.md`). Building QEMU yourself: apply `qemu-patch/fim-qemu-sdhci-sdma64-qemu-9.2.3.patch` to v9.2.3, or `fim-qemu-sdhci-sdma64.patch` to the XuanTie fork, branch `xuantie-qemu-9.0` |
| hfim-sim-qemu's icount plugin (`plugins/icount_breakpoint.c`) | built against that QEMU, in its `plugins/` directory | the golden's window histogram, and counting a large hit instance inside QEMU |
| xPack `riscv-none-elf-gcc` 12.x | `github.com/xpack-dev-tools/riscv-none-elf-gcc-xpack` | the HSS build hardcodes that compiler name |
| Zephyr SDK and a west workspace | `docs.zephyrproject.org` | verified with SDK 0.16.8 and Zephyr `d1978d9a35e`; no Zephyr source changes |

The campaigns name no `simulator:`, so FIM takes the riscv64 QEMU and gdb
from its toolchain configuration (`fim/configs/toolchains.json`, or
`toolchains.remote.json` on Linux), and the plugin from that QEMU's
`plugins/` directory. To run on an installed hfim-sim-qemu instead, add
`simulator: hfim-sim-qemu@9.2.3` to the campaigns; to point at a QEMU
built by hand, `qemu_path:` (and `gdb_path:` if needed).

`board.yaml` declares how hfim-core runs this board (`emulation:` and
`cpu.clusters`, read by hfim-core 1.11.3 or later): two gdb clusters and
no exit device. The U54s run in parallel as on silicon (QEMU's MTTCG, five
host threads per QEMU), so keep `--workers` near the host's cores divided
by 3 (24 on 64 cores). On a busy host a few percent of boots hang in the
HSS's timed handshakes; those runs inject nothing and are reported as
infrastructure failures. `emulation.timing: icount` would prevent them,
but it runs the harts one at a time and Zephyr then piles the work onto
one U54 (8-11 of pi's 16 workers, against 3-5 each in parallel), which is
not the board's behaviour; see the comment in `board.yaml`.

## Build

    export ZEPHYR_BASE=/path/to/zephyr                 # west-initialized
    export ZEPHYR_PYTHON=/path/to/venv/bin/python3     # west, pyelftools, pyyaml
    export XPACK_CC_DIR=/path/to/xpack-riscv-none-elf-gcc-12.x/bin
    ./tools/build_all.sh

With no arguments it builds this template's two benchmarks,
`benchmarks/zephyr_pi` into `build/zephyr_pi/` and
`benchmarks/zephyr_pktqueue` into `build/zephyr_pktqueue/`. For each one:
Zephyr forced to 4 CPUs (`zephyr/smp_4cpu.conf`), the patched HSS linked
at L2LIM `0x08000000`, the HSS boot image of that Zephyr ELF, and the GPT
image the SD card boots.

## Benchmarks

Both are Zephyr's own SMP samples turned into hfim benchmarks: they call
`fim_init()` where the measured work starts and `fim_exit(code)` where it
ends (`benchmarks/common/fim_zephyr.c`), and name their result as
observables in their `fim.yaml`. PolarFire under QEMU has no exit device,
so `fim_exit` only loops: FIM stops at it, reads the observables and takes
its argument as the exit code.

- `zephyr_pi` (`samples/arch/smp/pi`): 16 threads compute 240 digits of
  pi each, spread over the 4 cores. Observable: `th_buffer`, the 16
  results.
- `zephyr_pktqueue` (`samples/arch/smp/pktqueue`): 2 queues of 5000
  packet headers, each checked (CRC16) and moved by 5 threads. The headers
  come from a fixed generator instead of the sample's random one, so every
  run processes the same packets. The sample's own check ends the run with
  `fim_exit(1)`, the detected class. Observables: the headers and the
  count received per queue.

## Campaigns

Every injection stops at a point drawn from the golden's `[fim_init,
fim_exit)` window: an instruction weighted by how often it ran there, on
any of the four U54s, and a random one of its executions (the hit
instance K). A K in the hundreds of thousands, common in the hot loops, is
counted by the icount plugin inside QEMU rather than by gdb. QEMU runs
the U54s as parallel threads, so runs are not bit-exact reproducible (FIM
warns about it on every multicore campaign); the observables are.

| Campaign | Target |
|---|---|
| `zephyr_pi_buffer` | `th_buffer`, the 16 results |
| `zephyr_pi_counter` | `th_counter`, which main waits on |
| `zephyr_pi_threads` | `tthread`, the 16 `k_thread` objects |
| `zephyr_pi_register` | GPRs of U54_1 |
| `zephyr_pi_register_harts` | the same, on each U54 in turn (batch) |
| `zephyr_pktqueue_headers` | the 240000 header bytes |
| `zephyr_pktqueue_queues` | `sender[]`, the queues' head, tail and count |
| `zephyr_pktqueue_mutex` | `sender_queue_mtx[]`, the queues' `k_mutex` objects |
| `zephyr_pktqueue_register` | GPRs of U54_1 |

### What they give (2026-10-02, 40 injections each, `--workers 12`)

| Campaign | masked | sdc | detected | crash | timeout |
|---|---|---|---|---|---|
| `zephyr_pi_buffer` | 21 | 19 | | | |
| `zephyr_pi_counter` | | | | | 40 |
| `zephyr_pi_threads` | 39 | | | 1 | |
| `zephyr_pi_register` | 18 | 10 | | 7 | 4 |
| `zephyr_pktqueue_headers` | | 26 | 12 | | |
| `zephyr_pktqueue_queues` | 17 | | 2 | | 21 |
| `zephyr_pktqueue_mutex` | 14 | | | | 26 |
| `zephyr_pktqueue_register` | 23 | | 12 | | 5 |

`zephyr_pi_register_harts`:

| Hart | masked | sdc | crash | timeout |
|---|---|---|---|---|
| U54_1 | 19 | 11 | 6 | 4 |
| U54_2 | 16 | 10 | 9 | 5 |
| U54_3 | 16 | 11 | 10 | 3 |
| U54_4 | 20 | 11 | 6 | 3 |

3 of the 360 injections were infrastructure failures (the machine never
reached the drawn point), left out of the counts.

Reading them:

- `pi_counter` always times out: any change to the counter main waits on
  keeps it from reaching 0.
- `pktqueue_headers` splits by timing: a header flipped before a worker
  checks it fails its CRC (detected); one flipped after reaches the
  receiver queue corrupted, unnoticed (sdc).
- The four U54s give the same distribution: with the injection spread
  over the run, which core takes the flip does not matter for this
  workload. An earlier version that always injected at `test_thread`'s
  entry made U54_1 look different, because it was the core stopped there.

## Layout

- `benchmarks/`: `zephyr_pi`, `zephyr_pktqueue`, and `common/` with
  `fim_init`/`fim_exit`.
- `campaigns/`: the campaigns above, and `TEMPLATE.yaml.example` for a
  new one.
- `tools/build_all.sh`: Zephyr, HSS, boot image and SD image.
- `tools/make_gpt_image.py`: the GPT image, sized and typed the way the
  QEMU SD model and the HSS's `GPT_FindBootSectorIndex()` need it.
- `hss/`: one patch against Microchip's HSS, the known-good `hss.config`
  and `build-hss.sh`. `hss/PATCH_NOTES.md` explains each change.
- `qemu-patch/`: the SDHCI fix for the QEMU checkout.
- `zephyr/`: `smp_4cpu.conf`, which keeps 4 CPUs when an app's own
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

## A new benchmark

Copy `benchmarks/zephyr_pi` as a starting point: `fim_init()` and
`fim_exit()` from `benchmarks/common`, the result in a global named in
`fim.yaml`'s `observable_outputs`, and a deterministic input. Build it
with `./tools/build_all.sh benchmarks/<name> build/<name>`, then copy
`campaigns/TEMPLATE.yaml.example`. Check every symbol against the built
ELF, not the source.
