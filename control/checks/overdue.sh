#!/usr/bin/env bash
# Hourly look for a run that has been going or waiting longer than the limit in limits.json.
# It is in no queue, so a stuck run cannot hold it up. It reads, and posts at most one overdue
# notice per run. It has no power to write to the record.
set -euo pipefail
ROOT="$1"
CHECKS="$ROOT/control/checks"
source "$CHECKS/gitio.sh"
W="$RUNNER_TEMP/overdue"
mkdir -p "$W"
for state in queued in_progress waiting requested pending; do
  status="$(gh_api "/actions/runs?status=$state&per_page=100" "$W/runs-$state.json" || true)"
  [ "$status" = "200" ] || { echo "STOP overdue: the list of runs could not be read (status $status)"; exit 1; }
done
/usr/bin/python3 -I "$CHECKS/controller.py" overdue --limits "$ROOT/control/limits.json" --dir "$W" > "$W/overdue.tsv"
while IFS=$'\t' read -r run_ref title body_b64; do
  [ -n "$run_ref" ] || continue
  KIND="overdue run" RUN_REF="$run_ref" TITLE="$title" BODY_B64="$body_b64" bash "$CHECKS/notice.sh" "$ROOT"
done < "$W/overdue.tsv"
echo "OVERDUE CHECK OK"
