#!/usr/bin/env python3
"""Run a real FIM campaign (MemoryCampaign or RegisterCampaign) against
a Zephyr sample SD/GPT-booted on PolarFire, then classify each
injection's outcome from its own captured guest console
(guest_uart_serial in the YAML config) - not from the base runner's
UART-pattern/exit-code path, which these samples never trigger
(philosophers / synchronization run forever by design).

Usage:
    python3 tools/run_campaign.py <config.yaml>
    python3 tools/run_campaign.py <config.yaml> -n 6 --timeout 80

Must be run from the repo root (same convention as
hfim-template-polarfire-u54) - the config's hooks.injection_end command
and this script both resolve paths relative to PWD.

1. The campaign class is chosen from the YAML's target_types /
   fault_target (memory -> MemoryCampaign, register -> RegisterCampaign).
   Campaign.run() executes every injection through the real BaseCampaign
   hybrid loop: SD/GPT boot, breakpoint arrival at inject_at_symbol
   (reached only once the U54s are running Zephyr), fault applied, then
   the guest is resumed for the rest of the configured timeout with QEMU
   alive.
2. guest_uart_serial (the YAML config's fixed path) is overwritten by
   qemu_controller on every run; the config's hooks.injection_end copies
   it into that injection's own injection_outdir right after the run
   finishes, before the next injection can overwrite the shared file.
   This script reads back those per-injection archived copies, never the
   live shared path.
3. Each archived console is scored by how many times console_marker
   appears (the YAML's required console_marker), then classified
   relative to the campaign's own peak count (see classify_relative) -
   a run whose
   table/log stopped advancing early is a hang; everything else is
   masked. Any QEMU/GDB transport failure, or a missing console
   archive, is reported as infrastructure-error, never folded into hang - a boot that never
   reached the injection point is not evidence about the target at all.
"""
import argparse
import csv
import json
import os
import re
import sys

import yaml

from fim.analysis.classifier import is_infrastructure_message


def read_uart_file(path):
    if not path or not os.path.isfile(path):
        return b""
    with open(path, "rb") as f:
        return f.read()


def count_status_lines(uart_bytes, marker):
    """Count live-output redraws/lines containing marker in the captured
    console. A healthy philosophers run redraws "Philosopher N [...]"
    continuously; a healthy synchronization run keeps printing
    "Hello World". A hang freezes after the lines already in flight.
    """
    text = uart_bytes.decode("utf-8", errors="replace")
    return text.count(marker), text


def classify_relative(status_counts, min_ratio=0.5):
    """A single fixed line-count threshold would depend on this exact
    timeout/seed's boot time and is not portable to a different config.
    Score each run against the CAMPAIGN'S OWN peak count (the healthiest
    console), not the median: if a majority of faults hang, the median
    is itself a hung run and would invert the labels (seen on the
    synchronization sample, where 4/6 consoles froze at 1-2 lines and
    2/6 kept printing ~275). A run below min_ratio of that peak is a
    hang; everything else is masked. All-zero is hang. Returns a list
    of bool (True = hang) in the same order as status_counts.
    """
    if not status_counts:
        return []
    peak = max(status_counts)
    if peak == 0:
        return [True] * len(status_counts)
    threshold = peak * min_ratio
    return [c < threshold for c in status_counts]


# Zephyr's kernel/fatal.c prints this via LOG_ERR, so it only reaches the
# console when the build enables logging (CONFIG_LOG=y); with logging off
# a fatal error is silent and shows up as a console that stops advancing.
ZEPHYR_FATAL = "ZEPHYR FATAL ERROR"


def load_calibration(benchmark, timeout, terminating=False):
    """Fault-free reference for this benchmark. Count-based classification
    needs it measured with the same run length (a different timeout means
    different console counts); a terminating program is compared by its
    result lines, which do not depend on run length."""
    path = os.path.join("results", "calibration", benchmark, "calibration.json")
    if not os.path.isfile(path):
        return None
    with open(path) as fh:
        calib = json.load(fh)
    if terminating:
        if not calib.get("deterministic", False):
            print("WARNING: fault-free runs printed different result lines; "
                  "SDC cannot be told from noise. Ignoring calibration.",
                  file=sys.stderr)
            return None
        return calib
    if float(calib["duration_s"]) != float(timeout):
        print(f"WARNING: calibration ran {calib['duration_s']}s but this "
              f"campaign's timeout is {timeout}s; ignoring it.", file=sys.stderr)
        return None
    return calib


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def result_lines(text, marker):
    """Console lines containing marker, ANSI escapes stripped (same rule
    as tools/run_calibration.py, so both sides compare like with like)."""
    return [ANSI.sub("", ln).strip() for ln in text.splitlines() if marker in ln]


def classify_terminating(text, marker, calib, completion, detected):
    """Classify a run of a program that ends by itself (pi, pktqueue).

    crash    - Zephyr reported a fatal error
    detected - the program's own check caught it (a detected_patterns hit)
    hang     - it never printed a completion pattern before the timeout
    masked   - it finished with exactly the fault-free result lines
    sdc      - it finished, unaware, with different result lines
    """
    if ZEPHYR_FATAL in text:
        return "crash"
    if any(p in text for p in detected):
        return "detected"
    if not any(p in text for p in completion):
        return "hang"
    if result_lines(text, marker) == calib["reference_lines"]:
        return "masked"
    return "sdc"


def classify_calibrated(count, text, calib, sigmas=4.0, hang_ratio=0.5):
    """Classify one run against fault-free calibration runs
    (tools/run_calibration.py) rather than against the other injections.

    masked   - count within the fault-free noise (>= mean - sigmas*stdev)
    degraded - still printing, but clearly below anything a fault-free run
               produced (e.g. some philosophers blocked, others not)
    hang     - below hang_ratio of the fault-free mean
    crash    - Zephyr reported a fatal error, whatever the count
    """
    if ZEPHYR_FATAL in text:
        return "crash"
    floor = calib["mean"] - sigmas * calib["stdev"]
    if count >= floor:
        return "masked"
    if count >= hang_ratio * calib["mean"]:
        return "degraded"
    return "hang"


def peek_target_type(config_path):
    with open(config_path, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    target = raw.get("fault_target") or raw.get("fault")
    if not target:
        types = raw.get("target_types") or ["memory"]
        target = types[0]
    return str(target), raw


def make_campaign(config_path, target_type):
    if target_type == "register":
        from fim.campaigns.register_campaign import RegisterCampaign
        return RegisterCampaign(config_path)
    if target_type == "memory":
        from fim.campaigns.memory_campaign import MemoryCampaign
        return MemoryCampaign(config_path)
    print(
        f"unsupported target_type {target_type!r} on QEMU PolarFire "
        f"(only register and memory; cache/DRAM need gem5)",
        file=sys.stderr,
    )
    sys.exit(2)


def console_marker_for(campaign, raw):
    """console_marker names a substring that appears in every live output
    line of the target sample's console, used only to count how many
    lines a run produced (see classify_relative's docstring) - it is
    NOT read from any Zephyr/HSS source, so there is no reliable way to
    guess it from benchmark name alone. Every config this template ships
    sets console_marker explicitly; a config that doesn't is treated as
    a real gap in the config, not silently guessed at (a guessed marker
    that happens to never appear in a NEW sample's real output would
    silently classify every run as a hang - see classify_relative).
    """
    marker = campaign.config.get("console_marker") or raw.get("console_marker")
    if marker:
        return str(marker)
    raise SystemExit(
        "FAIL: config has no console_marker set. This is required (not "
        "guessed) because run_campaign.py's classify_relative() counts "
        "console lines containing this substring to tell a live run from "
        "a hung one - a wrong guess would silently misclassify every "
        "injection. Add e.g. console_marker: \"Hello World\" to the YAML, "
        "matching a substring that appears in every live status line this "
        "sample's own console prints."
    )


# FIM's own wording when the injection breakpoint was never reached (the
# guest did not get that far, e.g. the boot failed): no fault was applied.
NEVER_REACHED = (
    "without hitting breakpoint",
    "breakpoint not hit after",
    "failed to continue to breakpoint",
)


def is_infrastructure(r, console_archived):
    """A run that says nothing about the injected fault. A missing console
    archive counts: with no console there is nothing to classify, and
    reading it as zero lines would call the run a hang.
    """
    err = (r.error_message or "").lower()
    return (r.outcome == "infrastructure_failure"
            or is_infrastructure_message(err)
            or any(m in err for m in NEVER_REACHED)
            or not console_archived)


def main():
    parser = argparse.ArgumentParser(
        description="Run a PolarFire Zephyr FIM campaign and classify "
                    "from archived guest consoles.")
    parser.add_argument("config", help="campaign YAML")
    parser.add_argument("-n", "--num-injections", type=int, default=None,
                        help="override YAML num_injections")
    parser.add_argument("--timeout", type=int, default=None,
                        help="override YAML timeout (seconds)")
    parser.add_argument("--seed", type=int, default=None,
                        help="override YAML seed")
    parser.add_argument("--target-core", type=int, default=None,
                        help="override YAML target_core (which U54 hart, "
                             "0-3, to bind GDB to and inject on - see "
                             "PolarFire SoC TRM section 3.1.2, U54_1..4 "
                             "map to hart 1..4, i.e. target_core 0..3)")
    parser.add_argument("--target-cluster", type=int, default=None,
                        help="override YAML target_cluster (0=E51 "
                             "e-cluster, 1=U54 u-cluster)")
    parser.add_argument("--output-dir", type=str, default=None,
                        help="override YAML output_dir (e.g. to give each "
                             "hart in a sweep its own results subdir)")
    args = parser.parse_args()
    config_path = args.config

    target_type, raw = peek_target_type(config_path)
    campaign = make_campaign(config_path, target_type)
    if args.num_injections is not None:
        campaign.config["num_injections"] = args.num_injections
    if args.timeout is not None:
        campaign.config["timeout"] = args.timeout
    if args.seed is not None:
        campaign.config["seed"] = args.seed
        if getattr(campaign, "prng", None) is not None:
            campaign.prng.seed(args.seed)
    if args.target_core is not None:
        campaign.config["target_core"] = args.target_core
    if args.target_cluster is not None:
        campaign.config["target_cluster"] = args.target_cluster
    if args.output_dir is not None:
        campaign.config["output_dir"] = args.output_dir

    marker = console_marker_for(campaign, raw)

    results = campaign.run()
    out_dir = campaign.output_dir  # results/<campaign_name>/<campaign_id>, set in setup()

    # Each result's console was archived by the config's
    # hooks.injection_end (cp guest_uart_serial ->
    # <injection_outdir>/uart1_console.log) right after that injection's
    # QEMU process exited - this reads back that per-injection copy,
    # never the live guest_uart_serial path (which the NEXT injection may
    # already have overwritten by the time this loop runs, since
    # campaign.run() only returns once every injection has finished).
    entries = []
    for r in results:
        archive_path = os.path.join(
            out_dir, "injections", f"{r.injection_id:04d}", "uart1_console.log")
        console_archived = os.path.isfile(archive_path)
        uart_bytes = read_uart_file(archive_path)
        status_lines, text = count_status_lines(uart_bytes, marker)
        is_infra = is_infrastructure(r, console_archived)
        entries.append((r, is_infra, uart_bytes, status_lines, archive_path, text))

    # Pass 2: classify relative to the campaign's own peak count (only
    # over non-infrastructure runs - a transport failure never reached
    # the target at all and would only drag the peak's reference down).
    completion = campaign.config.get("completion_patterns") or []
    detected = raw.get("detected_patterns") or []
    terminating = bool(completion)
    calib = load_calibration(campaign.config.get("benchmark", ""),
                             campaign.config["timeout"], terminating)
    if terminating and calib is None:
        sys.exit("FAIL: a terminating benchmark needs a deterministic "
                 "calibration (tools/run_calibration.py) to tell SDC apart.")
    if calib is None:
        print("WARNING: no usable results/calibration/<benchmark>/calibration.json; "
              "falling back to the campaign-relative peak, which has no "
              "fault-free reference. Run tools/run_calibration.py first.",
              file=sys.stderr)
        non_infra_counts = [e[3] for e in entries if not e[1]]
        hang_iter = iter(classify_relative(non_infra_counts))

    rows = []
    for r, is_infra, uart_bytes, status_lines, archive_path, text in entries:
        if is_infra:
            outcome = "infrastructure-error"
        elif terminating:
            outcome = classify_terminating(text, marker, calib, completion, detected)
        elif calib is not None:
            outcome = classify_calibrated(status_lines, text, calib)
        elif ZEPHYR_FATAL in text:
            outcome = "crash"
        elif next(hang_iter):
            outcome = "hang"
        else:
            outcome = "masked"

        rows.append({
            "injection_id": r.injection_id,
            "outcome": outcome,
            "target_name": r.target_name,
            "original_value": hex(r.original_value) if r.original_value is not None else "",
            "faulty_value": hex(r.faulty_value) if r.faulty_value is not None else "",
            "bit_position": r.bit_position if r.bit_position is not None else "",
            "timed_out": bool(r.timed_out),
            "console_marker": marker,
            "status_lines": status_lines,
            "console_bytes": len(uart_bytes),
            "console_archive": archive_path if uart_bytes else "",
            "error_message": (r.error_message or "")[:200],
        })

    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "outcomes.csv"), "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else ["injection_id"])
        w.writeheader()
        w.writerows(rows)
    with open(os.path.join(out_dir, "run_summary.json"), "w") as fh:
        json.dump(rows, fh, indent=1)

    print(f"wrote {len(rows)} rows -> {out_dir}/outcomes.csv")
    print(f"console captures archived under -> {out_dir}/injections/<NNNN>/uart1_console.log")
    print(f"target_type={target_type} console_marker={marker!r}")
    classes = sorted({r["outcome"] for r in rows}) if rows else []
    print("outcome classes:", classes)
    for c in classes:
        n = sum(1 for r in rows if r["outcome"] == c)
        print(f"  {c}: {n}")
    # stuck-at is allowed to be a no-op (bit already at the stuck value);
    # only single_bit_flip must change the word.
    model = str(campaign.config.get("fault_model") or raw.get("fault_model") or "")
    if model.startswith("stuck_at"):
        flips_ok = True
        flip_note = "n/a (stuck-at may be a no-op)"
    else:
        flips_ok = all(r["original_value"] != r["faulty_value"]
                       for r in rows if r["outcome"] != "infrastructure-error")
        flip_note = str(flips_ok)
    print(f"flips ok (original != faulty): {flip_note}")


if __name__ == "__main__":
    main()
