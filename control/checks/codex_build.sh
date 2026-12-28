#!/usr/bin/env bash
# The builder, through the pinned Codex client on this temporary machine. Two uses:
#   prove   in preflight, before an attempt is counted: no key is given to this step
#   build   the real call: the only step that is given the OpenAI key. It has no GitHub token
# codex_run.py starts the client, watches it and judges the one reply. Whatever happens, the reason
# and the calls made are handed on when this script ends.
set -uo pipefail
ROOT="$1"
W="$2"
MODE="$3"
CONTROL="$ROOT/control"
CHECKS="$CONTROL/checks"
py() { /usr/bin/python3 -I "$@"; }
source "$CHECKS/codex_client.sh"
mkdir -p "$W/out"
cp "$CHECKS/ai_io.py" "$W/ai_io.py"
echo "OPENAI_NOT_FINISHED" > "$W/out/reason.txt"
standin=""
report() {
  if [ -n "$standin" ]; then kill "$standin" 2>/dev/null || true; fi
  py "$W/ai_io.py" outputs --reason "$W/out/reason.txt" --calls "$W/out/calls.json"
}
trap report EXIT

[ -s "$W/prompt.txt" ] || { echo "STOP builder: the assignment was not written"; exit 1; }
if ! codex_client_install "$CONTROL/limits.json" "$W/client"; then
  echo "OPENAI_CLIENT_NOT_VERIFIED" > "$W/out/reason.txt"
  exit 1
fi

if [ "$MODE" = "build" ]; then
  # Only if the address in limits.json is this machine itself: play the service here. In the trial
  # the address is OpenAI's own, and this does nothing.
  source "$CHECKS/standin.sh"
  standin_if_local "$(jq -r '.builder.address' "$CONTROL/limits.json")" "$CONTROL" "$W/standin" || exit 1
  # The fixed tests and the rehearsal files leave this machine before the client starts, including
  # the copy inside the fetched git data.
  rm -rf "$CONTROL/job" "$CONTROL/practice" "$ROOT/.git" || { echo "STOP builder: the fixed tests could not be cleared"; exit 1; }
  if [ -e "$CONTROL/job" ] || [ -e "$CONTROL/practice" ] || [ -e "$ROOT/.git" ] || [ -n "${GH_TOKEN:-}" ]; then
    echo "STOP builder: something that must be gone is still here"
    exit 1
  fi
fi

sudo --preserve-env=OPENAI_API_KEY /usr/bin/python3 -I "$CHECKS/codex_run.py" "$MODE" --limits "$CONTROL/limits.json" \
  --settings "$CONTROL/codex" --client "$CODEX_BIN" --prompt "$W/prompt.txt" --out "$W/out" \
  $([ "$MODE" = "prove" ] && printf -- '--control %s' "$CONTROL")
