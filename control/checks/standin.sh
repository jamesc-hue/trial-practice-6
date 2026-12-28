#!/usr/bin/env bash
# Start the stand-in only when a service address in limits.json is this machine itself. In the trial
# both addresses are the companies' own, so this does nothing. Sourced.

standin_if_local() {   # $1 = address, $2 = control folder, $3 = folder for its notes. Sets standin.
  local try
  standin=""
  case "$1" in http://127.0.0.1:*) ;; *) return 0 ;; esac
  mkdir -p "$3"
  /usr/bin/python3 -I "$2/checks/standin.py" "$1" "$2" "$3/seen" > "$3/log.txt" 2>&1 &
  standin="$!"
  for try in $(seq 50); do
    if grep -q "stand-in ready" "$3/log.txt"; then
      echo "PRACTICE: a stand-in on this machine plays the service. No AI is called."
      return 0
    fi
    sleep 0.2
  done
  echo "STOP stand-in: it did not start"
  return 1
}
