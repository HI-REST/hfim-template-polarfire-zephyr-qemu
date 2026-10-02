# Zephyr SMP build inputs

One small config fragment, applied on top of any Zephyr sample or app
targeting `mpfs_icicle/polarfire/smp` (`tools/build_all.sh` builds
`samples/arch/smp/pi` and `samples/arch/smp/pktqueue` with it).
It doesn't touch Zephyr's own source tree - it's passed to `west
build`/`cmake` as extra config, so it applies the same way to any sample.

## Zephyr needs no relocation - it boots at its own board-file address

An earlier version of this template shipped a devicetree overlay
relocating Zephyr's SRAM from `0x80000000` to `0x81000000`. **That
overlay is gone.** It existed to dodge a memory collision with the HSS
firmware - but the collision was self-inflicted: an earlier version of
`../hss/` ran the HSS itself from `0x80000000` (DDR), the exact address
Zephyr's own SMP board file (`mpfs_icicle_smp.dts`, upstream, unmodified)
correctly uses for `sram1`. Once `../hss/` was fixed to run from L2LIM
(`0x08000000`, where QEMU actually models real memory for firmware
outside DDR - see `../hss/PATCH_NOTES.md`) instead of DDR, the collision
stopped existing and Zephyr needed no changes at all. The SMP board
file was never wrong; moving the HSS into DDR is what broke it.

## smp_4cpu.conf - force real multi-core

    CONFIG_MP_MAX_NUM_CPUS=4
    CONFIG_MP_NUM_CPUS=4

The SMP board's own defconfig (`mpfs_icicle_smp_defconfig`) already sets
these, but a sample's own `prj.conf` can silently override them (the
`philosophers` sample's does, forcing `CPUS=1` - it predates any
multi-core PolarFire board and was never updated). Passing this as an
`EXTRA_CONF_FILE` re-asserts 4 cores regardless of what the sample's own
`prj.conf` says; Kconfig fragment order means the last one applied wins.
Confirmed via the generated `zephyr.dts`/`.config` in the build output,
not just reading source - the SMP board file's `zephyr,console = &uart1`
(not `uart0`, the base non-SMP board's console) was caught the same way.

## Building (example: pi)

    west build -b mpfs_icicle/polarfire/smp \
        -- \
        -DEXTRA_CONF_FILE=$PWD/smp_4cpu.conf \
        <path-to-zephyr>/samples/arch/smp/pi

    readelf -h build/zephyr/zephyr.elf | grep "Entry point"
    # expect: 0x80000000 (the SMP board's own default - no relocation)

`tools/build_all.sh` runs exactly this for `pi` and `pktqueue` by
default; pass a different sample path to build something else against
the same fragment.

## Zephyr's own console is a different UART from the HSS's

The SMP board's devicetree points `zephyr,console` at `&uart1`
(MMUART1), not `&uart0` (MMUART0, where the HSS's own console lives).
These are two physically distinct UARTs on real silicon and in QEMU's
model. `-nographic` alone only wires the first `-serial` (MMUART0/the
HSS) to stdio; Zephyr's own boot/app output needs a second `-serial`
pointed at MMUART1 to be visible at all. `qemu_controller.py`'s
`guest_uart_serial` parameter (wired through this repo's
`campaigns/*.yaml` as `guest_uart_serial:`) does this automatically for a
campaign; if driving QEMU by hand, add:

    -chardev file,id=uart1out,path=<file> -serial chardev:uart1out
