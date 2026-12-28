#!/usr/bin/env bash
# Fetch the pinned official Codex client and verify it before anything runs it. Sourced.
# The version, address and fingerprint are fixed in control/limits.json. A download that does
# not match the fingerprint is never unpacked or run.

codex_client_install() {   # $1 = limits.json, $2 = empty folder to use. Sets CODEX_BIN.
  local url want got
  url="$(jq -r '.codex.tarball_url' "$1")"
  want="$(jq -r '.codex.tarball_sha512_b64' "$1")"
  mkdir -p "$2/x"
  # The drill puts one download in place for all its plays. Its fingerprint is checked every time.
  if [ ! -s "$2/codex.tgz" ] && ! curl -sS --fail --location --max-time 300 -o "$2/codex.tgz" "$url"; then
    echo "STOP codex client: the pinned client could not be downloaded"
    return 1
  fi
  got="$(openssl dgst -sha512 -binary "$2/codex.tgz" | base64 -w0)"
  if [ "$got" != "$want" ]; then
    echo "STOP codex client: the download does not match the pinned fingerprint"
    return 1
  fi
  tar -xzf "$2/codex.tgz" -C "$2/x" --no-same-owner
  mapfile -t found < <(find "$2/x" -type f -name codex)
  if [ "${#found[@]}" -ne 1 ]; then
    echo "STOP codex client: expected exactly one program named codex, found ${#found[@]}"
    return 1
  fi
  CODEX_BIN="${found[0]}"
  chmod 0755 "$CODEX_BIN"
  echo "codex client $(jq -r '.codex.version' "$1") verified against its pinned fingerprint"
}
