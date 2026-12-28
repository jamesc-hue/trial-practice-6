#!/usr/bin/env bash
# One plain web request to one AI company. Sourced. The key is taken from AI_KEY and travels on a
# file descriptor: it is never written to disk and never placed on a command line. There is no retry
# here and none anywhere else: a second send could be charged twice.

ai_post() {   # $1 = service, $2 = address, $3 = file to send, $4 = file for the reply, $5 = seconds, $6 = most bytes back
  local key_header version_header=""
  case "$1" in
    openai) key_header="authorization: Bearer $AI_KEY" ;;
    anthropic) key_header="x-api-key: $AI_KEY"; version_header='header = "anthropic-version: 2026-10-21"' ;;
    *) echo "STOP: unknown service"; return 1 ;;
  esac
  rm -f "$4"
  CURL_EXIT=0
  HTTP_STATUS="$(curl -sS --max-time "$5" --max-filesize "$6" --retry 0 --max-redirs 0 -o "$4" -w '%{http_code}' -X POST \
    -H 'content-type: application/json' --data-binary "@$3" --config - "$2" 2> /dev/null <<CONFIG
header = "$key_header"
$version_header
CONFIG
)" || CURL_EXIT=$?
  HTTP_STATUS="${HTTP_STATUS:-000}"
}

usable_key() { [[ "$1" =~ ^[A-Za-z0-9_-]{20,400}$ ]]; }
