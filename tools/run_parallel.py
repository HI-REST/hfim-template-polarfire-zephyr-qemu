#!/usr/bin/env python3
"""Run one campaign as N parallel shards and merge their outcomes.

    python3 tools/run_parallel.py campaigns/zephyr_pi_results.yaml -n 300 -j 12

Each shard is an ordinary tools/run_campaign.py run in its own working
directory under <out>/shards/<k>/, which links build/, campaigns/, tools/
and results/calibration/ back to the repo. The guest console path in the
configs (results/guest_uart.log) is relative, so every shard gets its own
and no two QEMUs write the same file. GDB/QMP ports are picked free per
run by FIM and the SD image is attached snapshot=on, so they share it.

Shard k runs with seed + k: the whole run is reproducible from (config,
seed, -n, -j), and every merged row says which shard and seed made it.
Must be run from the repo root, like run_campaign.py.
"""
import argparse
import collections
import csv
import os
import subprocess
import sys
import time

REPO = os.getcwd()
LINKED = ("build", "campaigns", "tools")


def make_shard_dir(path):
    os.makedirs(os.path.join(path, "results"), exist_ok=True)
    for name in LINKED:
        link = os.path.join(path, name)
        if not os.path.lexists(link):
            os.symlink(os.path.join(REPO, name), link)
    calib = os.path.join(path, "results", "calibration")
    if not os.path.lexists(calib):
        os.symlink(os.path.join(REPO, "results", "calibration"), calib)


def split(n, j):
    base, extra = divmod(n, j)
    return [base + (1 if k < extra else 0) for k in range(j)]


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("config")
    p.add_argument("-n", "--num-injections", type=int, required=True)
    p.add_argument("-j", "--jobs", type=int, default=8)
    p.add_argument("--seed", type=int, default=1234)
    p.add_argument("--timeout", type=int, default=None)
    p.add_argument("--cores", default=None,
                   help="comma list of U54 target_core values (0-3); shard k "
                        "injects on cores[k %% len], so a register campaign "
                        "covers every hart instead of only the YAML's one")
    p.add_argument("--output-dir", required=True,
                   help="new directory for this run; never reused")
    args = p.parse_args()

    out = os.path.abspath(args.output_dir)
    if os.path.exists(out):
        sys.exit(f"FAIL: {out} exists; every run gets its own directory")
    config = os.path.relpath(os.path.abspath(args.config), REPO)
    sizes = [s for s in split(args.num_injections, args.jobs) if s]
    cores = [int(c) for c in args.cores.split(",")] if args.cores else []

    procs = []
    for k, size in enumerate(sizes):
        shard = os.path.join(out, "shards", f"{k:02d}")
        make_shard_dir(shard)
        cmd = [sys.executable, "tools/run_campaign.py", config,
               "-n", str(size), "--seed", str(args.seed + k),
               "--output-dir", "results/run"]
        if args.timeout is not None:
            cmd += ["--timeout", str(args.timeout)]
        core = cores[k % len(cores)] if cores else None
        if core is not None:
            cmd += ["--target-core", str(core)]
        log = open(os.path.join(shard, "run.log"), "w")
        procs.append((k, args.seed + k, core, shard, log,
                      subprocess.Popen(cmd, cwd=shard, stdout=log,
                                       stderr=subprocess.STDOUT)))
    print(f"{len(procs)} shards, {args.num_injections} injections -> {out}")

    start = time.time()
    for k, seed, _, shard, log, proc in procs:
        proc.wait()
        log.close()
        print(f"shard {k:02d} seed {seed}: exit {proc.returncode} "
              f"({time.time() - start:.0f}s)")

    rows, failed = [], []
    for k, seed, core, shard, _, proc in procs:
        found = False
        run_root = os.path.join(shard, "results", "run")
        for campaign_id in sorted(os.listdir(run_root)) if os.path.isdir(run_root) else []:
            path = os.path.join(run_root, campaign_id, "outcomes.csv")
            if not os.path.isfile(path):
                continue
            found = True
            with open(path, newline="") as fh:
                for r in csv.DictReader(fh):
                    rows.append({"shard": k, "seed": seed,
                                 "target_core": "" if core is None else core, **r})
        if proc.returncode != 0 or not found:
            failed.append(k)

    if rows:
        merged = os.path.join(out, "outcomes.csv")
        with open(merged, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        print(f"merged {len(rows)} rows -> {merged}")

    counts = collections.Counter(r["outcome"] for r in rows)
    valid = sum(v for o, v in counts.items() if o != "infrastructure-error")
    for outcome, v in counts.most_common():
        share = f"{100 * v / valid:5.1f}% of valid" if outcome != "infrastructure-error" and valid else ""
        print(f"  {outcome:22s} {v:5d}  {share}")
    if cores:
        print("  per core:")
        for c in cores:
            sub = collections.Counter(r["outcome"] for r in rows if r["target_core"] == c)
            print(f"    core {c}: " + ", ".join(f"{o} {v}" for o, v in sub.most_common()))
    if failed:
        sys.exit(f"FAIL: shards {failed} exited non-zero or wrote no outcomes "
                 f"(see their run.log)")


if __name__ == "__main__":
    main()
