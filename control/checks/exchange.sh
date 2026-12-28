#!/usr/bin/env bash
# The exchange: one other private project, on the owner's other login. A job pack comes in from it, and the
# result goes out to it. Only these two steps are given its key, which opens that one project and nothing else.
#   fetch    read the one pack the owner's id names. It is data: nothing in the exchange is ever run here
#   deliver  copy what the record holds about this piece of work to the exchange, and read it back
set -euo pipefail
ROOT="$1"
MODE="$2"
CHECKS="$ROOT/control/checks"
LIMITS="$ROOT/control/limits.json"
source "$CHECKS/gitio.sh"
py() { /usr/bin/python3 -I "$@"; }
W="$RUNNER_TEMP/exchange"
mkdir -p "$W"
stop() { echo "stop_reason=$1" >> "$GITHUB_OUTPUT"; echo "STOP exchange: $1"; exit 1; }
[ -n "${EXCHANGE_TOKEN:-}" ] || stop EXCHANGE_KEY_NOT_SET
address="$(jq -r '.exchange.address' "$LIMITS")"
ref="$(jq -r '.exchange.ref' "$LIMITS")"

exchange_fetch() {
  GH_TOKEN="$EXCHANGE_TOKEN" git_auth
  rm -rf "$W/repo"
  git -c init.defaultBranch=work init -q "$W/repo"
  git -C "$W/repo" config core.symlinks false
  retry git -C "$W/repo" fetch -q --depth 1 "$address" "$ref"
}

case "$MODE" in
  fetch)
    exchange_fetch || stop EXCHANGE_NOT_READABLE
    id="$(printf '%s' "${PACK:-}" | tr -d '[:space:]' | tr 'A-F' 'a-f')"
    if [[ "$id" =~ ^[0-9a-f]{64}$ ]] && ! git -C "$W/repo" show "FETCH_HEAD:packs/$id.json" > "$W/pack.json" 2> /dev/null; then
      rm -f "$W/pack.json"
    fi
    PACK="$id" py "$CHECKS/controller.py" pack-check --file "$W/pack.json" --limits "$LIMITS"
    ;;
  deliver)
    : "${WORK:?}"
    branch_fetch ledger "$W/ledger"
    for try in 1 2 3; do      # again if a new pack arrived in the exchange in the same moment
      exchange_fetch || stop EXCHANGE_NOT_READABLE
      git -C "$W/repo" checkout -q -B exchange FETCH_HEAD
      py "$CHECKS/controller.py" handover --ledger "$W/ledger" --work "$WORK" --run-id "$GITHUB_RUN_ID" --out "$W/repo"
      git -C "$W/repo" add -A -f "results/$WORK"
      git -C "$W/repo" -c user.name="trial-controller" -c user.email="trial-controller@users.noreply.github.com" \
        commit -q -m "result of $WORK (run $GITHUB_RUN_ID)"
      if git -C "$W/repo" push -q "$address" "HEAD:$ref"; then break; fi
      if [ "$try" = 3 ]; then stop EXCHANGE_NOT_WRITTEN; fi
      sleep 5
    done
    sent="$(git -C "$W/repo" rev-parse "HEAD:results/$WORK")"
    exchange_fetch
    if [ "$(git -C "$W/repo" rev-parse "FETCH_HEAD:results/$WORK")" != "$sent" ]; then stop EXCHANGE_NOT_WRITTEN; fi
    echo "delivered=yes" >> "$GITHUB_OUTPUT"
    echo "DELIVERED: read back from the exchange, and the same"
    ;;
  *) exit 1 ;;
esac
