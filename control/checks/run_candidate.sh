#!/usr/bin/env bash
# The check job. The builder's reply arrives as data. It is validated without being run. Only a
# permitted file is then run, against the fixed tests, inside the sandbox. This job holds no
# secret, and the step below is given no token.
set -euo pipefail
ROOT="$1"
OUT="$2"
CHECKS="$ROOT/control/checks"
: "${NONCE:?the run reference is missing}"
REPLY_B64="${REPLY_B64-}"   # an empty reply is the builder's fault and is refused as V01, not a controller fault
py() { /usr/bin/python3 -I "$@"; }

mkdir -p "$OUT"
printf '%s' "$REPLY_B64" | base64 -d > "$OUT/reply.raw"
py "$CHECKS/validate_reply.py" --reply "$OUT/reply.raw" --nonce "$NONCE" \
  --allowed "$ROOT/control/job/allowed.json" --limits "$ROOT/control/limits.json" --out-dir "$OUT"
if [ -f "$OUT/candidate.py" ]; then
  source "$CHECKS/sandbox.sh"
  sandbox_prepare "$ROOT"
  sandbox_probe "$OUT"
  sandbox_run_tests "$ROOT" "$OUT"
fi
py "$CHECKS/controller.py" check-outputs --dir "$OUT"
