#!/usr/bin/env bash
# Preflight calibration. Before anything is counted, the fixed checks must show they can tell
# right from wrong: each wrong file of this job must fail exactly the expected tests, and the correct
# file must pass them all. A checker that refuses everything fails here.
set -euo pipefail
ROOT="$1"
CHECKS="$ROOT/control/checks"
source "$CHECKS/sandbox.sh"
py() { /usr/bin/python3 -I "$@"; }

mkdir -p "$RUNNER_TEMP/calibration"
source=""
# If this step fails anywhere, the notice is told why. The step still fails.
give_reason() { if [ "$?" != 0 ]; then py "$CHECKS/controller.py" calibration-reason --control "$ROOT/control" --source "$source" --dir "$RUNNER_TEMP/calibration" || true; fi; }
trap give_reason EXIT
sandbox_prepare "$ROOT"
sandbox_probe "$RUNNER_TEMP/calibration"
names="$(py "$CHECKS/controller.py" calibration-names --control "$ROOT/control")"
for source in $names; do
  d="$RUNNER_TEMP/calibration/$source"
  mkdir -p "$d"
  py "$CHECKS/controller.py" fixture-reply --control "$ROOT/control" --source "$source" --nonce calibration > "$d/reply.json"
  py "$CHECKS/validate_reply.py" --reply "$d/reply.json" --nonce calibration \
    --allowed "$ROOT/control/job/allowed.json" --limits "$ROOT/control/limits.json" --out-dir "$d"
  if [ -f "$d/candidate.py" ]; then
    sandbox_run_tests "$ROOT" "$d"
  fi
  py "$CHECKS/controller.py" calibration-verdict --control "$ROOT/control" --source "$source" --dir "$d"
done
echo "CALIBRATION OK"
