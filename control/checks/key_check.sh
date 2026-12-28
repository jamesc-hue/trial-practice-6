#!/usr/bin/env bash
# One tiny call to one AI company, to prove that the key and the exact model work. It counts no
# attempt. This step holds one key, has no GitHub token, and sends once.
set -uo pipefail
ROOT="$1"
W="$2"
SERVICE="$3"
CONTROL="$ROOT/control"
CHECKS="$CONTROL/checks"
LIMITS="$CONTROL/limits.json"
py() { /usr/bin/python3 -I "$@"; }
source "$CHECKS/ai_post.sh"
source "$CHECKS/standin.sh"
mkdir -p "$W"
up="${SERVICE^^}"
echo "${up}_NOT_FINISHED" > "$W/reason.txt"
standin=""
report() {
  if [ -n "$standin" ]; then kill "$standin" 2>/dev/null || true; fi
  rm -f "$W/response.json"
  py "$CHECKS/ai_io.py" outputs --reason "$W/reason.txt" --calls "$W/calls.json"
}
trap report EXIT
stop() { echo "${up}_$1" > "$W/reason.txt"; echo "STOP key check: ${up}_$1"; exit 1; }

case "$SERVICE" in
  openai) address="$(jq -r '.builder.address' "$LIMITS")"; path="/responses" ;;
  anthropic) address="$(jq -r '.review.address' "$LIMITS")"; path="/messages" ;;
  *) exit 1 ;;
esac
[ -n "${AI_KEY:-}" ] || stop KEY_NOT_SET
usable_key "$AI_KEY" || stop KEY_NOT_USABLE
standin_if_local "$address" "$CONTROL" "$W/standin" || exit 1
py "$CHECKS/ai_io.py" key-request --limits "$LIMITS" --service "$SERVICE" --out "$W/request.json" || exit 1
py "$CHECKS/ai_io.py" sent --limits "$LIMITS" --what "key-$SERVICE" --calls "$W/calls.json" || exit 1
ai_post "$SERVICE" "$address$path" "$W/request.json" "$W/response.json" "$(jq -r '.key_check.timeout_seconds' "$LIMITS")" 1000000
py "$CHECKS/ai_io.py" key-judge --limits "$LIMITS" --service "$SERVICE" --http-status "$HTTP_STATUS" \
  --curl-exit "$CURL_EXIT" --response "$W/response.json" --calls "$W/calls.json" --reason "$W/reason.txt" || exit 1
[ ! -s "$W/reason.txt" ]
