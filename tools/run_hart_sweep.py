#!/usr/bin/env python3
"""Run the same campaign config against every U54 hart in turn (instead
of the single fixed target_core every campaigns/*.yaml ships with),
producing one outcomes.csv per hart plus a combined summary.

Usage:
    python3 tools/run_hart_sweep.py <config.yaml> [-n N] [--timeout T] [--hart-only 0]

Why this exists (and when it actually tells you something new)
----------------------------------------------------------------
Every config in campaigns/ pins target_core: 0 (the first U54 - see
README.md's "What's actually in each directory" for why: it's the hart
GDB binds to before continuing to inject_at_symbol). That is a fixed,
deliberate choice per campaign, not a limitation of the fault model
itself - GDB can bind to any of the 4 U54 harts (target_core 0..3, see
the PolarFire SoC MSS Technical Reference Manual, DS60001702S, sections
3.1.1-3.1.2: the E51 is hart 0 and U54_1..4 are harts 1..4). This script sweeps that choice instead of hardcoding it.

Whether sweeping harts produces DIFFERENT results depends on the fault
type, and this script does not pretend otherwise:

- target_types: [register]  - genuinely per-hart. A GPR lives in that
  one hart's register file; corrupting it on hart 0 has zero effect on
  harts 1-3, which keep running with their own unrelated register
  state. Sweeping here answers a real question: "does this specific
  hart's execution context matter to the outcome," and a symmetric
  SMP kernel should (and, per this template's own audit against the
  TRM - see hss/PATCH_NOTES.md) show the same masked/hang distribution
  regardless of which hart is hit, PROVING the 4 U54s are running
  symmetric, independent register state rather than one of them being
  special-cased.

- target_types: [memory] with a target_variable in Zephyr's shared DDR
  (fork_objs, _kernel, thread_a_sem, etc.) - the injected BYTES land in
  the same physical memory location no matter which hart's GDB context
  issues the write (this template's own audit confirmed dCache
  coherency between U54 cores is real hardware, not something Zephyr
  manages in software - see hss/PATCH_NOTES.md's cache-coherence
  section). Sweeping target_core here does NOT change where the fault
  lands - only which hart's GDB thread was selected at the moment of
  the breakpoint stop, which is otherwise irrelevant to a memory
  write. Running the sweep against a memory campaign is still valid
  (it's a rerun with a different seed-independent GDB binding, useful
  as a sanity check that results don't spuriously depend on GDB
  plumbing) but it does NOT sample 4 different fault sites the way it
  does for register campaigns - this script prints an explicit note
  saying so before running one, rather than silently implying
  otherwise.

Output layout: results/<campaign_name>_hartsweep/hart<N>/... (one full
independent run_campaign.py invocation per hart, own output_dir so
results never collide), plus results/<campaign_name>_hartsweep/
summary.csv aggregating masked/hang/infrastructure-error counts per
hart side by side.
"""
import argparse
import csv
import os
import subprocess
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# PolarFire SoC has exactly 4 U54 application cores (hart 1-4 in TRM
# terms); target_core is 0-indexed against that group (0-3). Source:
# PolarFire SoC MSS Technical Reference Manual, DS60001702S, 3.1.1-3.1.2.
NUM_U54_HARTS = 4


def main():
    parser = argparse.ArgumentParser(
        description="Sweep a campaign config across all 4 U54 harts.")
    parser.add_argument("config", help="campaign YAML (any campaigns/*.yaml)")
    parser.add_argument("-n", "--num-injections", type=int, default=None)
    parser.add_argument("--timeout", type=int, default=None)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--hart-only", type=int, default=None,
                         help="run only this one hart (0-3) instead of "
                              "sweeping all 4 - useful to re-run a single "
                              "hart from a prior sweep")
    args = parser.parse_args()

    with open(args.config, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    campaign_name = raw.get("campaign_name", os.path.splitext(os.path.basename(args.config))[0])
    target_types = raw.get("target_types") or []

    if "register" in target_types:
        print(f"[{campaign_name}] register campaign: sweeping harts samples "
              f"4 genuinely independent fault sites (one GPR file per hart).")
    elif "memory" in target_types:
        print(f"[{campaign_name}] memory campaign: fork_objs/_kernel/etc. "
              f"live in shared coherent DDR (see hss/PATCH_NOTES.md) - "
              f"sweeping target_core reruns the SAME fault site from a "
              f"different hart's GDB binding, it does NOT sample 4 "
              f"different memory locations. Useful as a binding-sanity "
              f"check, not as a 4x independent-site sweep.")
    else:
        print(f"[{campaign_name}] unrecognized target_types {target_types!r}; "
              f"sweeping anyway, but this script has not reasoned about "
              f"whether hart choice matters for this fault type.")

    harts = [args.hart_only] if args.hart_only is not None else list(range(NUM_U54_HARTS))
    for h in harts:
        if not (0 <= h < NUM_U54_HARTS):
            print(f"FAIL: hart {h} out of range 0-{NUM_U54_HARTS - 1}", file=sys.stderr)
            sys.exit(2)

    sweep_dir = os.path.join(ROOT, "results", f"{campaign_name}_hartsweep")
    os.makedirs(sweep_dir, exist_ok=True)

    per_hart_outcomes = {}
    for hart in harts:
        hart_out = os.path.join(sweep_dir, f"hart{hart}")
        print(f"\n===== hart {hart} (U54_{hart + 1}) -> {hart_out} =====")
        cmd = [sys.executable, os.path.join(HERE, "run_campaign.py"), args.config,
               "--target-core", str(hart), "--output-dir", hart_out]
        if args.num_injections is not None:
            cmd += ["-n", str(args.num_injections)]
        if args.timeout is not None:
            cmd += ["--timeout", str(args.timeout)]
        if args.seed is not None:
            cmd += ["--seed", str(args.seed)]
        rc = subprocess.run(cmd, cwd=ROOT).returncode
        if rc != 0:
            print(f"hart {hart}: run_campaign.py exited {rc}", file=sys.stderr)
            continue

        # Find the outcomes.csv run_campaign.py just wrote (it's nested
        # under a campaign_id subdir this script doesn't control).
        found = None
        for dirpath, _dirnames, filenames in os.walk(hart_out):
            if "outcomes.csv" in filenames:
                found = os.path.join(dirpath, "outcomes.csv")
                break
        if not found:
            print(f"hart {hart}: no outcomes.csv found under {hart_out}", file=sys.stderr)
            continue
        with open(found, newline="") as fh:
            rows = list(csv.DictReader(fh))
        counts = {}
        for row in rows:
            counts[row["outcome"]] = counts.get(row["outcome"], 0) + 1
        per_hart_outcomes[hart] = counts
        print(f"hart {hart}: {counts}")

    if not per_hart_outcomes:
        print("\nno hart produced results", file=sys.stderr)
        sys.exit(1)

    all_outcomes = sorted({o for c in per_hart_outcomes.values() for o in c})
    summary_path = os.path.join(sweep_dir, "summary.csv")
    with open(summary_path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["hart", "u54_name"] + all_outcomes + ["total"])
        for hart in sorted(per_hart_outcomes):
            counts = per_hart_outcomes[hart]
            total = sum(counts.values())
            w.writerow([hart, f"U54_{hart + 1}"] +
                       [counts.get(o, 0) for o in all_outcomes] + [total])

    print(f"\nwrote {summary_path}")


if __name__ == "__main__":
    main()
