#!/usr/bin/env bash
# Hourly sweep, by ordinary software. It closes attempts whose run has gone, and makes sure
# every run that ended in the last two days has its notice (one per rehearsal, not one for each
# run inside it). It cannot accept anything. A run that is stuck is reported by overdue.sh, because
# this sweep waits in the same queue as the run it would report.
set -euo pipefail
ROOT="$1"
CHECKS="$ROOT/control/checks"
source "$CHECKS/gitio.sh"
py() { /usr/bin/python3 -I "$@"; }
W="$RUNNER_TEMP/watchdog"
LEDGER="$RUNNER_TEMP/ledger"
mkdir -p "$W"

run_status() {   # $1 = run id. Prints completed, not_found, another GitHub status, or unknown.
  local status
  status="$(gh_api "/actions/runs/$1" "$W/run.json" || true)"
  case "$status" in
    200) jq -r '.status // "unknown"' "$W/run.json" ;;
    404) echo not_found ;;
    *) echo unknown ;;
  esac
}

# 1. Attempts that were started and never closed.
branch_fetch ledger "$LEDGER"
py "$CHECKS/controller.py" open-attempts --ledger "$LEDGER" > "$W/open.txt"
while read -r work attempt run_id; do
  [ -n "$work" ] || continue
  py "$CHECKS/controller.py" vanish --ledger "$LEDGER" --control "$ROOT/control" \
    --work "$work" --attempt "$attempt" --run-status "$(run_status "$run_id")"
done < "$W/open.txt"
branch_push ledger "$LEDGER" "watchdog (run $GITHUB_RUN_ID)"

# 2. Results on record from the last two days: post any notice that is missing.
py "$CHECKS/controller.py" notices --ledger "$LEDGER" --max-age-hours 48 > "$W/notices.tsv"
while IFS=$'\t' read -r run_ref title body_b64; do
  [ -n "$run_ref" ] || continue
  RUN_REF="$run_ref" TITLE="$title" BODY_B64="$body_b64" bash "$CHECKS/notice.sh" "$ROOT"
done < "$W/notices.tsv"

# 3. Trial runs that GitHub says ended in the last two days but that left no record at all.
since="$(date -u -d '48 hours ago' +%Y-%m-%dT%H:%M:%SZ)"
: > "$W/recent.tsv"
for workflow in trial.yml job.yml; do
  status="$(gh_api "/actions/workflows/$workflow/runs?status=completed&per_page=50" "$W/runs.json" || true)"
  [ "$status" = "200" ] || { echo "STOP watchdog: the list of runs could not be read (status $status)"; exit 1; }
  SINCE="$since" jq -r '.workflow_runs[] | select(.created_at >= env.SINCE and .actor.login != "github-actions[bot]") | [(.id | tostring), (.conclusion // "unknown")] | @tsv' \
    "$W/runs.json" >> "$W/recent.tsv"
done
py "$CHECKS/controller.py" recorded-runs --ledger "$LEDGER" > "$W/recorded.txt"
while IFS=$'\t' read -r run_ref conclusion; do
  [[ "$run_ref" =~ ^[0-9]{1,20}$ ]] || continue
  if grep -qx "$run_ref" "$W/recorded.txt"; then continue; fi
  [[ "$conclusion" =~ ^[a-z_]{1,30}$ ]] || conclusion="unknown"
  RUN_REF="$run_ref" TITLE="[trial] run $run_ref | no record: ENDED WITHOUT A RECORD" \
    BODY_B64="$(printf 'ENDED WITHOUT A RECORD. GitHub shows this run finished (%s) but it wrote nothing to the record. Nothing was accepted.' "$conclusion" | base64 -w0)" \
    bash "$CHECKS/notice.sh" "$ROOT"
done < "$W/recent.tsv"

# 4. Rehearsals that ended without giving their one result. (If one was given, nothing is posted.)
status="$(gh_api "/actions/workflows/rehearse.yml/runs?status=completed&per_page=50" "$W/rehearsals.json" || true)"
[ "$status" = "200" ] || { echo "STOP watchdog: the list of rehearsals could not be read (status $status)"; exit 1; }
SINCE="$since" jq -r '.workflow_runs[] | select(.created_at >= env.SINCE) | .id' "$W/rehearsals.json" > "$W/rehearsals.txt"
while read -r run_ref; do
  [[ "$run_ref" =~ ^[0-9]{1,20}$ ]] || continue
  RUN_REF="$run_ref" TITLE="[trial] run $run_ref | rehearsal: ENDED WITHOUT A RESULT" \
    BODY_B64="$(printf 'ENDED WITHOUT A RESULT. This is for the AI Chief of Staff evaluator. There is nothing for you to fix.' | base64 -w0)" \
    bash "$CHECKS/notice.sh" "$ROOT"
done < "$W/rehearsals.txt"
echo "WATCHDOG OK"
