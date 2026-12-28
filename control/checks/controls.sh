#!/usr/bin/env bash
# Preflight: read what this job's own token can see about the locks, and let controller.py judge.
# What software cannot see (who has access, connected apps, keys) is on the owner's checklist.
set -euo pipefail
ROOT="$1"
OUT="$2"
CHECKS="$ROOT/control/checks"
source "$CHECKS/gitio.sh"
mkdir -p "$OUT"

fetch() {   # $1 = path, $2 = file
  local status
  status="$(gh_api "$1" "$2" || true)"
  if [ "$status" != "200" ]; then
    echo "stop_reason=CONTROLS_UNREADABLE" >> "$GITHUB_OUTPUT"
    echo "STOP controls: CONTROLS_UNREADABLE (GitHub answered $status for ${1:-the project})"
    exit 2
  fi
}

fetch "" "$OUT/repo.json"
fetch "/rules/branches/main" "$OUT/rules-main.json"
fetch "/rules/branches/ledger" "$OUT/rules-ledger.json"
fetch "/rules/branches/zz-new-branch-probe" "$OUT/rules-new.json"
/usr/bin/python3 -I "$CHECKS/controller.py" controls --dir "$OUT"
