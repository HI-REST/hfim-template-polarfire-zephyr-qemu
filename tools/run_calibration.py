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
import re
import statistics
import sys
import time

import yaml

from fim.core.qemu_controller import (
    QEMUController, alloc_free_tcp_port, qemu_kwargs_from_config)


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def result_lines(text, marker):
    """The lines that carry the program's result: every console line
    containing console_marker, ANSI escapes stripped. Timing lines are left
    out by choosing a marker that does not match them."""
    return [ANSI.sub("", ln).strip() for ln in text.splitlines() if marker in ln]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("config")
    ap.add_argument("-n", "--runs", type=int, default=5)
    ap.add_argument("--duration", type=float, default=None,
                    help="seconds per run (default: the config's timeout)")
    ap.add_argument("--parallel", action="store_true",
                    help="run all N at once, to measure under the same host "
                         "load as a campaign run with -j N")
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

    def launch(i):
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
        qemu.resume_vm()
        return console, qemu, time.monotonic() + duration

    batches = [list(range(1, args.runs + 1))] if args.parallel else \
        [[i] for i in range(1, args.runs + 1)]
    counts = []
    references = []
    for batch in batches:
        running = []
        try:
            for i in batch:
                running.append(launch(i))
            # Each run gets exactly `duration` from its own start, not from
            # the last launch, or the first ones would run longer.
            for _, qemu, deadline in running:
                time.sleep(max(0.0, deadline - time.monotonic()))
                qemu.stop()
        finally:
            for _, qemu, _ in running:
                qemu.stop()
        for i, (console, _, _) in zip(batch, running):
            with open(console, "rb") as fh:
                text = fh.read().decode("utf-8", errors="replace")
            n = text.count(marker)
            counts.append(n)
            references.append(result_lines(text, marker))
            print(f"run {i}/{args.runs}: {n} x {marker!r}", flush=True)

    mean = statistics.mean(counts)
    summary = {
        "config": args.config,
        "benchmark": cfg["benchmark"],
        "console_marker": marker,
        "duration_s": duration,
        "parallel": len(batches[0]),
        "counts": counts,
        "mean": mean,
        "min": min(counts),
        "max": max(counts),
        "stdev": statistics.stdev(counts) if len(counts) > 1 else 0.0,
        "min_over_max": min(counts) / max(counts) if max(counts) else 0.0,
        # For a program that terminates: its result lines, and whether every
        # fault-free run printed exactly the same ones. A benchmark whose
        # fault-free result varies cannot tell SDC from noise this way.
        "reference_lines": references[0],
        "deterministic": all(r == references[0] for r in references),
    }
    with open(os.path.join(out_dir, "calibration.json"), "w") as fh:
        json.dump(summary, fh, indent=1)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
