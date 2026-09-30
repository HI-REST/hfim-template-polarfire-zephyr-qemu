#!/usr/bin/env python3
"""Fault-free calibration runs for a campaign config.

Boots the exact machine a campaign would (same QEMUController arguments,
built by FIM's qemu_kwargs_from_config), lets it run for the config's
timeout WITHOUT injecting anything, and counts console_marker in the
guest console. Repeating that N times measures how much the console
count varies with no fault at all - the noise floor any hang/masked
threshold in tools/run_campaign.py has to clear to mean something.

Usage (from the repo root, fim importable):
    python3 tools/run_calibration.py campaigns/zephyr_philosophers_forkobjs.yaml -n 5

Writes results/calibration/<benchmark>/calibration.json plus one
console file per run. The timing only approximates a campaign run: a
campaign also spends time stopped at the injection breakpoint, which a
free run does not.
"""
import argparse
import json
import os
import statistics
import sys
import time

import yaml

from fim.core.qemu_controller import (
    QEMUController, alloc_free_tcp_port, qemu_kwargs_from_config)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("config")
    ap.add_argument("-n", "--runs", type=int, default=5)
    ap.add_argument("--duration", type=float, default=None,
                    help="seconds per run (default: the config's timeout)")
    args = ap.parse_args()

    with open(args.config) as fh:
        cfg = yaml.safe_load(fh)
    marker = cfg.get("console_marker")
    if not marker:
        sys.exit("FAIL: config has no console_marker")
    duration = args.duration or float(cfg["timeout"])
    # Keyed by benchmark, not campaign: every config that boots the same
    # sample for the same timeout shares one fault-free reference.
    out_dir = os.path.join("results", "calibration", cfg["benchmark"])
    os.makedirs(out_dir, exist_ok=True)

    counts = []
    for i in range(1, args.runs + 1):
        console = os.path.join(out_dir, f"run_{i:02d}_uart1.log")
        run_cfg = dict(cfg, guest_uart_serial=console)
        qemu = QEMUController(
            elf_path=cfg["elf_path"],
            qemu_binary=cfg["qemu_path"],
            gdb_port=alloc_free_tcp_port(),
            qmp_port=alloc_free_tcp_port(),
            **qemu_kwargs_from_config(run_cfg, "virt", "rv64"),
        )
        qemu.start()
        try:
            qemu.resume_vm()
            time.sleep(duration)
        finally:
            qemu.stop()
        with open(console, "rb") as fh:
            n = fh.read().decode("utf-8", errors="replace").count(marker)
        counts.append(n)
        print(f"run {i}/{args.runs}: {n} x {marker!r}", flush=True)

    mean = statistics.mean(counts)
    summary = {
        "config": args.config,
        "benchmark": cfg["benchmark"],
        "console_marker": marker,
        "duration_s": duration,
        "counts": counts,
        "mean": mean,
        "min": min(counts),
        "max": max(counts),
        "stdev": statistics.stdev(counts) if len(counts) > 1 else 0.0,
        "min_over_max": min(counts) / max(counts) if max(counts) else 0.0,
    }
    with open(os.path.join(out_dir, "calibration.json"), "w") as fh:
        json.dump(summary, fh, indent=1)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
