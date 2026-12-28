#!/usr/bin/env bash
# Plays the fixed plan in control/job/rehearsal.json: starts each run, waits for it, and lets
# controller.py compare the record with the plan. Stops at the first step that is not as expected.
# No AI, no choice, and no power to write to the record: the runs it starts do that, in their queue.
set -euo pipefail
ROOT="$1"
STAGE="$2"
CONTROL="$ROOT/control"
CHECKS="$CONTROL/checks"
source "$CHECKS/gitio.sh"
py() { /usr/bin/python3 -I "$@"; }
W="$RUNNER_TEMP/rehearse"
LEDGER="$RUNNER_TEMP/ledger"
mkdir -p "$W"
: > "$W/lines.txt"
echo '{}' > "$W/empty.json"
RUN=""

report() { py "$CHECKS/controller.py" rehearsal-report --control "$CONTROL" --stage "$STAGE" --run-id "$GITHUB_RUN_ID" --lines "$W/lines.txt" --ledger "$LEDGER"; }
trap report EXIT

start() {        # $1 = workflow file, $2 = its inputs. Sets RUN to the new run's id.
  local status
  jq -n --argjson inputs "$2" '{ref: "main", inputs: $inputs}' > "$W/start.json"
  status="$(gh_api_post "/actions/workflows/$1/dispatches" "$W/start.json" "$W/started.json" || true)"
  [ "$status" = "200" ] || { echo "STOP rehearse: $1 could not be started (status $status)"; return 1; }
  RUN="$(jq -r '.workflow_run_id // empty' "$W/started.json")"
  [[ "$RUN" =~ ^[0-9]{1,20}$ ]] || { echo "STOP rehearse: GitHub gave no run id"; return 1; }
  echo "started $1 as run $RUN"
}

wait_until() {   # $1 = run id, $2 = in_progress or completed, $3 = which try of that run. Sets CONCLUSION.
  local status now try
  while true; do
    status="$(gh_api "/actions/runs/$1" "$W/run.json" || true)"
    if [ "$status" = "200" ]; then
      now="$(jq -r '.status // ""' "$W/run.json")"
      try="$(jq -r '.run_attempt // 0' "$W/run.json")"
      if [ "$try" -ge "$3" ] && { [ "$now" = "$2" ] || [ "$now" = "completed" ]; }; then
        CONCLUSION="$(jq -r '.conclusion // "none"' "$W/run.json")"
        return 0
      fi
    fi
    sleep 15
  done
}

wait_admitted() {  # $1 = run id. Returns once the attempt has been counted.
  local status
  while true; do
    status="$(gh_api "/actions/runs/$1/jobs?per_page=100" "$W/jobs.json" || true)"
    if [ "$status" = "200" ] && jq -e 'any(.jobs[]; (.name | startswith("2 admit")) and .conclusion == "success")' "$W/jobs.json" > /dev/null; then return 0; fi
    if [ "$(gh_api "/actions/runs/$1" "$W/run.json" || true)" = "200" ] && [ "$(jq -r '.status' "$W/run.json")" = "completed" ]; then return 0; fi
    sleep 5
  done
}

declare -A RUNS
py "$CHECKS/controller.py" rehearsal-steps --control "$CONTROL" --stage "$STAGE" > "$W/steps.tsv"
while IFS=$'\t' read -r n what workflow of inputs <&3; do
  branch_fetch ledger "$LEDGER"
  before="$(git -C "$LEDGER" rev-parse HEAD)"
  CONCLUSION=""
  case "$what" in
    run)
      start "$workflow" "$inputs"
      wait_until "$RUN" completed 1
      ;;
    rerun)       # GitHub's own re-run of an earlier step's run
      RUN="${RUNS[$of]}"
      status="$(gh_api_post "/actions/runs/$RUN/rerun" "$W/empty.json" "$W/rerun.json" || true)"
      [ "$status" = "201" ] || { echo "STOP rehearse: GitHub did not accept the re-run (status $status)"; exit 1; }
      wait_until "$RUN" completed 2
      ;;
    cancel)
      start "$workflow" "$inputs"
      wait_admitted "$RUN"
      status="$(gh_api_post "/actions/runs/$RUN/cancel" "$W/empty.json" "$W/cancel.json" || true)"
      [ "$status" = "202" ] || { echo "STOP rehearse: GitHub did not accept the cancel (status $status)"; exit 1; }
      wait_until "$RUN" completed 1
      cancelled="$RUN"
      start watchdog.yml '{}'      # if the cancelled run left no result, the sweep must close it
      wait_until "$RUN" completed 1
      RUN="$cancelled"
      ;;
    *) echo "STOP rehearse: unknown step"; exit 1 ;;
  esac
  RUNS[$n]="$RUN"
  branch_fetch ledger "$LEDGER"
  py "$CHECKS/controller.py" rehearsal-judge --control "$CONTROL" --stage "$STAGE" --step "$n" --ledger "$LEDGER" \
    --run-id "$RUN" --conclusion "$CONCLUSION" --before "$before" --after "$(git -C "$LEDGER" rev-parse HEAD)" --lines "$W/lines.txt"
done 3< "$W/steps.tsv"
