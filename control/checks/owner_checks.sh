#!/usr/bin/env bash
# Checks the owner starts by hand. No AI, and no key.
#   install-check    the record branch starts exactly as reviewed, and holds nothing but key checks
#   notice-test      one test notice, to see whether it reaches the phone, once, with no email
#   drill            play every way a paid call can fail, against stand-ins on this machine
#   clear-halt       remove a halt, after the owner has read why it was set
set -euo pipefail
ROOT="$1"
MODE="$2"
CHECKS="$ROOT/control/checks"
source "$CHECKS/gitio.sh"
py() { /usr/bin/python3 -I "$@"; }
W="$RUNNER_TEMP/owner-checks"
mkdir -p "$W"

case "$MODE" in
  install-check)
    git_auth
    git -c init.defaultBranch=work init -q "$W/ledger"
    git -C "$W/ledger" fetch -q "https://github.com/${GITHUB_REPOSITORY}.git" refs/heads/ledger
    git ls-remote --heads "https://github.com/${GITHUB_REPOSITORY}.git" > "$W/heads.txt"
    {
      git -C "$W/ledger" rev-parse FETCH_HEAD | sed 's/^/head /'
      git -C "$W/ledger" rev-list --max-parents=0 FETCH_HEAD | sed 's/^/root /'
      git -C "$W/ledger" rev-list --min-parents=2 FETCH_HEAD | sed 's/^/merge /'
      git -C "$W/ledger" log --min-parents=1 --name-status --no-renames --format= FETCH_HEAD | sed '/^$/d; s/^/change /'
    } > "$W/story.txt"
    py "$CHECKS/controller.py" install-check --limits "$ROOT/control/limits.json" --heads "$W/heads.txt" --story "$W/story.txt"
    ;;
  notice-test)
    RUN_REF="$GITHUB_RUN_ID" TITLE="[trial] run $GITHUB_RUN_ID | TEST: this is only a test notice" \
      BODY_B64="$(printf 'TEST ONLY. If this reached your phone once, and no email came, notices work. Nothing was run.' | base64 -w0)" \
      bash "$CHECKS/notice.sh" "$ROOT"
    ;;
  drill)
    source "$CHECKS/codex_client.sh"
    codex_client_install "$ROOT/control/limits.json" "$W/client"
    env -u GH_TOKEN /usr/bin/python3 -I "$CHECKS/drill.py" "$ROOT" "$W/client/codex.tgz"
    ;;
  clear-halt)
    branch_fetch ledger "$W/ledger"
    if [ ! -f "$W/ledger/state/halt.json" ]; then
      echo "no halt is set: nothing changed"
      exit 0
    fi
    echo "the halt being cleared was: $(jq -r '.reason // "unknown"' "$W/ledger/state/halt.json" | tr -cd 'A-Za-z0-9_ -' | cut -c1-80)"
    mkdir -p "$W/ledger/state/cleared"
    mv "$W/ledger/state/halt.json" "$W/ledger/state/cleared/halt-cleared-by-run-$GITHUB_RUN_ID.json"
    branch_push ledger "$W/ledger" "halt cleared by the owner (run $GITHUB_RUN_ID)"
    echo "HALT CLEARED. The old halt record is kept under state/cleared/."
    ;;
  *)
    echo "STOP owner-checks: unknown check"
    exit 1
    ;;
esac
