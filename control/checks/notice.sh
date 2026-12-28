#!/usr/bin/env bash
# One notice per run: an issue that is assigned to the owner and names the owner. How it reaches
# the phone depends on the owner's notification settings. If a notice of this kind for this run
# already exists, nothing is posted. KIND is "run" (a result) or "overdue run" (still not finished).
set -euo pipefail
ROOT="$1"
source "$ROOT/control/checks/gitio.sh"
: "${RUN_REF:?}" "${TITLE:?}"
[[ "$RUN_REF" =~ ^[0-9]{1,20}$ ]] || { echo "STOP notice: bad run reference"; exit 1; }
KIND="${KIND:-run}"
W="$(mktemp -d)"

status="$(gh_api "/issues?state=all&per_page=100&sort=created&direction=desc" "$W/issues.json" || true)"
[ "$status" = "200" ] || { echo "STOP notice: the existing notices could not be listed (status $status)"; exit 1; }
if PREFIX="[trial] $KIND $RUN_REF " jq -e 'any(.[]; (.title // "") | startswith(env.PREFIX))' "$W/issues.json" > /dev/null; then
  echo "a notice for run $RUN_REF already exists: nothing posted"
  exit 0
fi

body="$(printf '%s' "${BODY_B64-}" | base64 -d)"
OWNER="$GITHUB_REPOSITORY_OWNER" T="$TITLE" B="$body" jq -n \
  '{title: env.T, body: ("@" + env.OWNER + "\n\n" + env.B), assignees: [env.OWNER]}' > "$W/new.json"
status="$(gh_api_post "/issues" "$W/new.json" "$W/created.json" || true)"
[ "$status" = "201" ] || { echo "STOP notice: the notice could not be posted (status $status)"; exit 1; }
echo "notice posted for run $RUN_REF"
