#!/usr/bin/env python3
"""Classify a finished run_parallel.py run again, from its archived consoles.

    python3 tools/reclassify.py campaigns/<config>.yaml results/par/<run>

For when the classification inputs change after the injections ran, e.g.
a calibration measured again with the campaign's own timeout. It reads
each row's archived console and applies the same rules as
tools/run_campaign.py, against the calibration in results/calibration/.
Infrastructure errors stay as they were. Writes outcomes_reclassified.csv
next to outcomes.csv, which is left untouched, with the old outcome kept
in a previous_outcome column.
"""
import collections
import csv
import os
import sys

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_campaign import (  # noqa: E402
    classify_calibrated, classify_terminating, count_status_lines,
    load_calibration, read_uart_file)


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    config_path, run_dir = sys.argv[1:]
    with open(config_path) as fh:
        cfg = yaml.safe_load(fh)
    marker = cfg["console_marker"]
    completion = cfg.get("completion_patterns") or []
    detected = cfg.get("detected_patterns") or []
    terminating = bool(completion)
    calib = load_calibration(cfg["benchmark"], cfg["timeout"], terminating)
    if calib is None:
        sys.exit("FAIL: no calibration matching this config; nothing to "
                 "classify against")

    with open(os.path.join(run_dir, "outcomes.csv"), newline="") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r["previous_outcome"] = r["outcome"]
        if r["outcome"] == "infrastructure-error":
            continue
        console = os.path.join(run_dir, "shards", f"{int(r['shard']):02d}",
                               r["console_archive"])
        count, text = count_status_lines(read_uart_file(console), marker)
        if terminating:
            r["outcome"] = classify_terminating(text, marker, calib,
                                                completion, detected)
        else:
            r["outcome"] = classify_calibrated(count, text, calib)

    out = os.path.join(run_dir, "outcomes_reclassified.csv")
    with open(out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    counts = collections.Counter(r["outcome"] for r in rows)
    valid = sum(v for o, v in counts.items() if o != "infrastructure-error")
    print(f"{run_dir}: calibration mean {calib.get('mean')} "
          f"stdev {calib.get('stdev')} -> {out}")
    for outcome, v in counts.most_common():
        share = (f"{100 * v / valid:5.1f}% of valid"
                 if outcome != "infrastructure-error" and valid else "")
        print(f"  {outcome:22s} {v:5d}  {share}")
    if any(r["target_core"] != "" for r in rows):
        for c in sorted({r["target_core"] for r in rows}):
            sub = collections.Counter(r["outcome"] for r in rows
                                      if r["target_core"] == c)
            print(f"    core {c}: " + ", ".join(f"{o} {v}" for o, v in sub.most_common()))


if __name__ == "__main__":
    main()
