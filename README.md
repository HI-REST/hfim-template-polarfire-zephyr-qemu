# hfim-template-polarfire-zephyr-qemu

Fault injection into Zephyr running SMP on the four U54 cores of a
Microchip PolarFire SoC, under QEMU, booted the way the silicon boots:
the E51 runs Microchip's HSS, which reads a GPT partition table off an SD
card and starts the Zephyr image it finds there.

From a machine with hfim and Docker:

    hfim init polarfire-zephyr-qemu ~/my-polarfire-campaigns
    cd ~/my-polarfire-campaigns
    hfim setup
    hfim run campaigns/zephyr_pi_register_random.yaml --workers 2

`hfim setup` installs what `hfim.yaml` pins: `hfim-sim-qemu` 9.2.4 and its
QEMU fix.

The first `hfim run` builds the benchmark (Zephyr, the HSS and the SD
card image, in a Docker image this template defines; see Build), takes
the golden reference, then classifies every injection as masked, sdc,
detected, crash or timeout. Later runs reuse all three.

Unlike a bare-metal loop linked into the HSS itself, this template has a
real OS between the fault and the result: a scheduler moving threads across four
cores and shared kernel objects.

## What you need

| Piece | How | Why |
|---|---|---|
| hfim-core 1.14 or later | `hfim update` (from 1.13 or older: `hfim update v1.14.0`) | builds with this template's own command, boots an injection again when the HSS hangs, and everything the board needs (firmware boot, no exit device, the hit counted in QEMU) |
| hfim-sim-qemu 9.2.4 | `hfim setup` | QEMU 9.2.4 with the `microchip-icicle-kit` machine and the SDHCI fix the SD boot needs (`qemu-patch/README.md`), and the icount plugin with its PC-hit trigger |
| Docker | your distribution | the toolchain image the benchmarks are built in |

`hfim.yaml` pins `hfim-sim-qemu@9.2.4`, and every campaign follows it.
`board.yaml` requires the QEMU fix `sdhci-v4-sdma`
(`emulation.requires_qemu_patches`), and hfim-core refuses to start on a
package that does not list it under `qemu_patches`, as 9.2.3 from its
release tag does not. To run on a QEMU
built by hand instead, replace `simulator:` with `qemu_path:` (and
`gdb_path:`); hfim-core cannot check that QEMU for the fix, and without it
the HSS never reads the SD card and every run times out.

`board.yaml` declares how hfim-core runs this board (`emulation:` and
`cpu.clusters`): two gdb clusters and no exit device. The U54s run in
parallel as on silicon (QEMU's MTTCG, five host threads per QEMU), so keep
`--workers` near the host's cores divided by 3 (21 on 64 cores).

Now and then a run never reaches the point drawn for it: 1 in 500 on an
idle 64-core server, up to 11 in 500 when it was busier. The one examined
with hfim-core's stall record (`infra_diagnostics/` in the campaign
directory) was the HSS hung in its own start-up, every hart still in
L2LIM, before it read the SD card. When a run never reaches `fim_init`,
nothing has been injected, so hfim-core boots the same injection again,
up to twice; one that fails three times is reported as an infrastructure
failure. `emulation.timing: icount` would
avoid the hang, but it runs the harts one at a time and Zephyr then piles
the work onto one U54 (8-11 of pi's 16 workers, against 3-5 each in
parallel), which is not the board's behaviour; see the comment in
`board.yaml`.

## Install

Install hfim first ([Install](https://github.com/HI-REST/hfim-docs#install)),
then:

    hfim init polarfire-zephyr-qemu ~/my-polarfire-campaigns
    cd ~/my-polarfire-campaigns
    hfim setup                              # hfim-sim-qemu 9.2.4

A repository made with `hfim init` takes this template's later fixes with
`hfim template update`, run inside it (your campaigns and results stay;
nothing is committed for you); `hfim setup` then installs what the new pins
ask for. A repository on 9.2.3 moves to 9.2.4 that way. `hfim setup` builds
the package's Docker image; with `HFIM_RUNTIME=native` it builds QEMU on
this machine instead, which needs QEMU's build tools.

## Build

`hfim run` builds a benchmark when a file its campaign boots is missing,
or when its sources changed since it was built (its directory, plus the
`build_inputs` in `hfim.yaml`: the shared code, the Zephyr config, the
HSS patch and the build scripts), with the command `hfim.yaml` names
(`build: tools/build_all.sh`). To build
by hand:

    hfim build benchmarks/zephyr_pi        # into build/zephyr_pi/
    ./tools/build_all.sh                   # both benchmarks

`tools/build_all.sh` needs Zephyr, the Zephyr SDK and the xPack
`riscv-none-elf-gcc` the HSS build names. It builds them into a Docker
image the first time (`tools/Dockerfile.build`: Zephyr `d1978d9a35e`
without west modules, SDK 0.16.8's riscv64 toolchain, xPack 12.1.0-2;
several minutes, once) and runs itself there. The image is `linux/amd64`
on every machine: on an arm64 one (a Mac with Apple Silicon) Docker
emulates it, which is slower but gives the same compilers, so a benchmark
builds the same way on a laptop and on a Server. To use a toolchain of your
own instead, set all three:

    export ZEPHYR_BASE=/path/to/zephyr
    export ZEPHYR_PYTHON=/path/to/venv/bin/python3     # west, pyelftools, pyyaml
    export XPACK_CC_DIR=/path/to/xpack-riscv-none-elf-gcc-12.x/bin

For each benchmark it builds: Zephyr forced to 4 CPUs
(`zephyr/smp_4cpu.conf`), the patched HSS linked at L2LIM `0x08000000`,
the HSS boot image of that Zephyr ELF, and the GPT image the SD card
boots, into `build/<benchmark>/`.

## Benchmarks

Both are Zephyr's own SMP samples turned into hfim benchmarks: they call
`fim_init()` where the measured work starts and `fim_exit(code)` where it
ends (`benchmarks/common/fim_zephyr.c`); `campaigns/<benchmark>/<benchmark>.yaml`
names their result as observables. PolarFire under QEMU has no exit device,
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
| `zephyr_pi_isr_stacks` | each U54's interrupt stack, drawn per injection |
| `zephyr_pi_idle_threads` | each U54's idle thread (`k_thread`), drawn per injection |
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
memory campaigns, except where the memory is a hart's own:
`zephyr_pi_isr_stacks` and `zephyr_pi_idle_threads` target Zephyr's
per-CPU interrupt stacks and idle threads with `memory_per_core: true`,
and each fault lands in the slice of the U54 it draws. The benchmarks
publish Zephyr's CPU-to-hart map in `fim_cpu_hart`
(`benchmarks/common/fim_zephyr.c`), so the slice follows the U54 even if
Zephyr booted on another one. The point where the fault is injected is drawn among all
four U54s' executions whatever `target_core` is: `target_core` picks the
hart whose registers take the flip at that moment.

### What they give (2026-10-05, 500 injections each, seed 2026, `--workers 24`)

These ran on QEMU 9.2.3 with the same SD fix, built from hfim-sim-qemu's
main before it was released as 9.2.4 (QEMU 9.2.4).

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

35 of the 6000 injections were infrastructure failures, left out of the
counts: 2 could not connect gdb, and 33 never reached the drawn point
(see What you need; hfim-core 1.11.5 boots such a run again when it never
reached `fim_init`).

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
  `fim_init`/`fim_exit`. Code and its build files only.
- `campaigns/`: the campaigns above, and `TEMPLATE.yaml.example` for a
  new one. Each campaign file holds its experiment (seed, injections,
  target, fault model, timeout) and includes two shared files:
  `<benchmark>/<benchmark>.yaml` (the benchmark, its build outputs and its
  observables) and `shared/icicle.yaml` (the U54 cluster, the guest
  console and the crash text). The file you run wins over what it
  includes, and the first file of an `include:` list over the next.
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
`fim_exit()` from `benchmarks/common`, the result in a global, and a
deterministic input. Build it with
`./tools/build_all.sh benchmarks/<name> build/<name>`. Copy
`campaigns/zephyr_pi/zephyr_pi.yaml` to `campaigns/<name>/<name>.yaml`
and name the benchmark, its build outputs and that global under
`observable_outputs`; then copy `campaigns/TEMPLATE.yaml.example` for each
campaign. Check every symbol against the built ELF, not the source.
