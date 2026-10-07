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
| hfim-sim-qemu 9.2.3, built from its commit `c8df0f3` or later | upstream QEMU with the `microchip-icicle-kit` machine and the SDHCI fix the SD boot needs (`qemu-patch/README.md`). Building QEMU yourself: apply `qemu-patch/fim-qemu-sdhci-sdma64-qemu-9.2.3.patch` to v9.2.3, or `fim-qemu-sdhci-sdma64.patch` to the XuanTie fork, branch `xuantie-qemu-9.0` |
| hfim-sim-qemu's icount plugin (`plugins/icount_breakpoint.c`) | built against that QEMU, in its `plugins/` directory | the golden's window histogram, and counting a large hit instance inside QEMU |
| xPack `riscv-none-elf-gcc` 12.x | `github.com/xpack-dev-tools/riscv-none-elf-gcc-xpack` | the HSS build hardcodes that compiler name |
| Zephyr SDK and a west workspace | `docs.zephyrproject.org` | verified with SDK 0.16.8 and Zephyr `d1978d9a35e`; no Zephyr source changes |

The campaigns name no `simulator:`, so FIM takes the riscv64 QEMU and gdb
from its toolchain configuration (`fim/configs/toolchains.json`, or
`toolchains.remote.json` on Linux), and the plugin from that QEMU's
`plugins/` directory. To run on an installed hfim-sim-qemu instead, add
`simulator: hfim-sim-qemu@9.2.3` to the campaigns; to point at a QEMU
built by hand, `qemu_path:` (and `gdb_path:` if needed).

`board.yaml` requires the QEMU fix `sdhci-v4-sdma`
(`emulation.requires_qemu_patches`). On an installed hfim-sim-qemu,
hfim-core checks that the package's manifest lists it under
`qemu_patches` and refuses to start if not: a build older than `c8df0f3`
has to be rebuilt. A QEMU from the toolchain configuration or `qemu_path`
cannot be checked; hfim-core warns and runs it, and without the fix the HSS
never reads the SD card and every run times out.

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

## Install

On a machine that already runs hfim (another template, such as Nezha):

    hfim update 1.11.3                                 # or later
    cd ~/hfim-sim-qemu && git pull                     # wherever its checkout is
    hfim sim install hfim-sim-qemu ~/hfim-sim-qemu     # rebuilds QEMU with the fix
    hfim init polarfire-zephyr ~/my-polarfire-campaigns
    cd ~/my-polarfire-campaigns && hfim doctor

Then build the benchmarks (below), add `simulator: hfim-sim-qemu@9.2.3` to
the campaigns you run, and `hfim run` them. On a machine without hfim,
install it first (hfim-docs, "Install"); the rest is the same. A native
(non-Docker) hfim-sim-qemu is rebuilt with its `install.sh` instead.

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
| `zephyr_pi_register_random` | GPRs of any U54, drawn per injection |
| `zephyr_pi_register_some` | GPRs of U54_1 or U54_3, drawn per injection |
| `zephyr_pi_register_harts` | the same as `zephyr_pi_register`, on each U54 in turn (batch) |
| `zephyr_pktqueue_headers` | the 240000 header bytes |
| `zephyr_pktqueue_queues` | `sender[]`, the queues' head, tail and count |
| `zephyr_pktqueue_mutex` | `sender_queue_mtx[]`, the queues' `k_mutex` objects |
| `zephyr_pktqueue_register` | GPRs of U54_1 |

### Multicore campaigns

PolarFire has two CPU clusters, each its own gdb inferior: cluster 0 is the
E51 (hart 0), cluster 1 the four U54s (harts 1-4). `board.yaml` says which
hart is in which (`cpu.harts[].cluster`). A campaign picks the cluster with
`target_cluster` and the hart within it with `target_core`, so U54_1..4 are
`target_cluster: 1`, `target_core: 0..3`.

`target_core` decides where a register fault lands:

| `target_core` | Each injection hits | Example |
|---|---|---|
| `0` | U54_1, always | `zephyr_pi_register` |
| `[0, 2]` | U54_1 or U54_3, drawn with the seed | `zephyr_pi_register_some` |
| `random`, or left out | one of U54_1..4, drawn with the seed | `zephyr_pi_register_random` |

To spread a campaign's injections across the four U54s, use
`zephyr_pi_register_random`: each injection hits one of U54_1..4, about a
quarter each, and never the E51, which is in the other cluster. The E51
is only targeted by a campaign that sets `target_cluster: 0`, and none
here does. The hart each injection drew is in the `target_core` column of
`injections.csv` (0 = U54_1 ... 3 = U54_4), so one random campaign can be
split by U54 afterwards.
To get one result directory per hart instead, run a batch with one entry
per `target_core` (`zephyr_pi_register_harts`). A memory fault lands in
memory every hart shares, so `target_core` makes no difference to the
memory campaigns. The point where the fault is injected is drawn among all
four U54s' executions whatever `target_core` is: `target_core` picks the
hart whose registers take the flip at that moment.

### What they give (2026-10-05, 500 injections each, seed 2026, `--workers 24`)

| Campaign | masked | sdc | detected | crash | timeout |
|---|---|---|---|---|---|
| `zephyr_pi_buffer` | 257 | 241 | | | |
| `zephyr_pi_counter` | | 2 | | | 496 |
| `zephyr_pi_threads` | 496 | | | 3 | 1 |
| `zephyr_pi_register` | 241 | 105 | | 95 | 57 |
| `zephyr_pktqueue_headers` | | 222 | 273 | | |
| `zephyr_pktqueue_queues` | 290 | 7 | 72 | | 126 |
| `zephyr_pktqueue_mutex` | 122 | | | | 367 |
| `zephyr_pktqueue_register` | 289 | 1 | 49 | | 158 |

`zephyr_pi_register_harts`:

| Hart | masked | sdc | crash | timeout |
|---|---|---|---|---|
| U54_1 | 248 | 103 | 97 | 52 |
| U54_2 | 227 | 112 | 105 | 55 |
| U54_3 | 238 | 102 | 103 | 57 |
| U54_4 | 244 | 93 | 104 | 55 |

35 of the 6000 injections were infrastructure failures (the machine never
reached the drawn point, mostly an HSS boot hung on the loaded host, so
nothing was injected), left out of the counts.

Reading them:

- `pi_counter` nearly always times out: almost any change to the counter
  main waits on keeps it from reaching 0.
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
