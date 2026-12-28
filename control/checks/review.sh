#!/usr/bin/env bash
# The independent check. Two plain HTTPS requests to the Messages API: no tools, no client
# program, and nothing that can write. This is the only step that is given the Anthropic key. Each
# request is sent once. It has a limit on time and on the length of the reply.
#
# Note for reviewers: raw HTTP is deliberate here. This is a shell job that must install nothing.
set -uo pipefail
ROOT="$1"
W="$2"
CONTROL="$ROOT/control"
CHECKS="$CONTROL/checks"
LIMITS="$CONTROL/limits.json"
py() { /usr/bin/python3 -I "$@"; }
source "$CHECKS/ai_post.sh"
source "$CHECKS/standin.sh"
mkdir -p "$W"
echo "ANTHROPIC_NOT_FINISHED" > "$W/reason.txt"
standin=""
report() {
  if [ -n "$standin" ]; then kill "$standin" 2>/dev/null || true; fi
  rm -f "$W"/response*.json
  py "$CHECKS/ai_io.py" outputs --reason "$W/reason.txt" --calls "$W/calls.json"
}
trap report EXIT
fail() { echo "STOP review: $1"; exit 1; }
stop() { echo "ANTHROPIC_$1" > "$W/reason.txt"; fail "ANTHROPIC_$1"; }

# 1. Missing controls stop the job.
AI_KEY="${ANTHROPIC_API_KEY:-}"
unset ANTHROPIC_API_KEY
[ -n "$AI_KEY" ] || stop KEY_NOT_SET
usable_key "$AI_KEY" || stop KEY_NOT_USABLE
export AI_KEY      # review.py looks for the key in every reply
: "${NONCE:?}" "${MANIFEST:?}" "${CANDIDATE_B64:?}" "${CANDIDATE_SHA256:?}" "${CHECK_EVIDENCE_B64:?}"
address="$(jq -r '.review.address' "$LIMITS")"
standin_if_local "$address" "$CONTROL" "$W/standin" || exit 1

# 2. The exact file and its test results, as data. The file is never run here.
printf '%s' "$CANDIDATE_B64" | base64 -d > "$W/candidate.py" || fail "the file could not be read"
printf '%s  %s\n' "$CANDIDATE_SHA256" "$W/candidate.py" | sha256sum --check --status \
  || fail "the file handed to the checker is not the file that was tested"
printf '%s' "$CHECK_EVIDENCE_B64" | base64 -d > "$W/check.json" || fail "the test results could not be read"

send() {           # $1 = 1 or 2. Other arguments go to review.py. One send, written down before it is made.
  local n="$1"
  shift
  py "$CHECKS/ai_io.py" sent --limits "$LIMITS" --what checker --calls "$W/calls.json" || return 1
  ai_post anthropic "$address/messages" "$W/request$n.json" "$W/response$n.json" \
    "$(jq -r '.review.timeout_seconds' "$LIMITS")" "$(jq -r '.review.reply_max_bytes' "$LIMITS")"
  py "$CHECKS/review.py" "check$n" --control "$CONTROL" --request "$W/request$n.json" --response "$W/response$n.json" \
    --http-status "$HTTP_STATUS" --curl-exit "$CURL_EXIT" --calls "$W/calls.json" --reason "$W/reason.txt" --out "$W/call$n.json" "$@"
}

# 3. Call 1: what does the objective require? (No file, no tests.)
py "$CHECKS/review.py" request1 --control "$CONTROL" --out "$W/request1.json" || fail "request 1 could not be written"
send 1 || fail "call 1 gave no usable reply"

# 4. Call 2, only if the checker reads the objective the same way as the fixed tests.
if [ "$(jq -r '.agree' "$W/call1.json")" = "true" ]; then
  py "$CHECKS/review.py" request2 --control "$CONTROL" --candidate "$W/candidate.py" \
    --check-evidence "$W/check.json" --out "$W/request2.json" || fail "request 2 could not be written"
  send 2 --candidate "$W/candidate.py" --nonce "$NONCE" --manifest "$MANIFEST" || fail "call 2 gave no usable reply"
fi

py "$CHECKS/review.py" outputs --call1 "$W/call1.json" --call2 "$W/call2.json" || fail "the result could not be handed on"
: > "$W/reason.txt"
