#!/usr/bin/env bash
# Run every QEMU-supported campaign type this template ships, sequentially
# (shared guest_uart.log + default gdb/qmp ports). Override count/timeout
# for a shorter lab pass:
#   NUM_INJECTIONS=6 TIMEOUT=80 ./tools/run_validation_suite.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
cd "$ROOT"

export PYTHONPATH="${FIM_PATH:-${PYTHONPATH:-}}"
if ! python3 -c "import fim" 2>/dev/null; then
    echo "FAIL: fim is not importable. Set FIM_PATH to the FIM checkout (the one with sd_image_path support)." >&2
    exit 1
fi

N="${NUM_INJECTIONS:-8}"
T="${TIMEOUT:-80}"
SUITE_DIR="$ROOT/results/validation_suite"
mkdir -p "$SUITE_DIR"
SUMMARY="$SUITE_DIR/suite_summary.txt"
: > "$SUMMARY"

CONFIGS=(
    campaigns/zephyr_philosophers_forkobjs.yaml
    campaigns/zephyr_philosophers_forkobjs_stuck0.yaml
    campaigns/zephyr_philosophers_forkobjs_stuck1.yaml
    campaigns/zephyr_philosophers_kernel.yaml
    campaigns/zephyr_philosophers_register.yaml
    campaigns/zephyr_synchronization_sems.yaml
)

echo "validation suite: n=$N timeout=$T" | tee -a "$SUMMARY"
echo "fim: $(python3 -c 'import fim,os; print(os.path.dirname(fim.__file__))')" | tee -a "$SUMMARY"

for cfg in "${CONFIGS[@]}"; do
    name="$(basename "$cfg" .yaml)"
    log="$SUITE_DIR/${name}.log"
    echo
    echo "===== $name =====" | tee -a "$SUMMARY"
    if [[ "$cfg" == *synchronization* && ! -f "$ROOT/build/sync/zephyr_sd.img" ]]; then
        echo "SKIP $name: build/sync/zephyr_sd.img missing (build the synchronization sample first)" | tee -a "$SUMMARY"
        continue
    fi
    set +e
    python3 "$ROOT/tools/run_campaign.py" "$cfg" -n "$N" --timeout "$T" \
        2>&1 | tee "$log"
    rc=${PIPESTATUS[0]}
    set -e
    echo "exit=$rc" | tee -a "$SUMMARY"
    tail -n 12 "$log" | tee -a "$SUMMARY"
done

echo
echo "wrote $SUMMARY"
