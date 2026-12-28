#!/usr/bin/env bash
# Fixed sandbox for running one untrusted file against the fixed tests. Linux runner only.
# Sourced by run_candidate.sh and calibrate.sh.
#
# Inside the sandbox: no network, a private process list, no view of /home, /root, /tmp, /mnt,
# /run, /var/tmp or /dev/shm, an unprivileged user, an empty environment, a read-only folder, and
# limits on time, memory, processes and output. sandbox_probe proves these on the runner, or
# the job stops. Nothing the untrusted file prints is ever shown in the job log.

SANDBOX_BOX=/opt/trial-sandbox

sandbox_prepare() {   # $1 = folder that holds control/
  sudo -n rm -rf "$SANDBOX_BOX"
  sudo -n mkdir -p "$SANDBOX_BOX"
  sudo -n cp "$1/control/checks/sandbox_main.py" "$1/control/job/tests.py" "$SANDBOX_BOX/"
  sudo -n chown -R root:root "$SANDBOX_BOX"
  sudo -n chmod -R a=rX,u+w "$SANDBOX_BOX"
}

sandbox_exec() {      # run sandbox_main.py with the given arguments, inside the sandbox
  sudo -n unshare --net --mount --pid --fork --mount-proc -- /bin/bash -c '
    set -e
    # -n: without it, mount makes its own folder /run/mount inside the freshly hidden /run
    for d in /home /root /tmp /mnt /run /var/tmp /dev/shm; do
      if [ -d "$d" ]; then mount -n -t tmpfs -o size=1m,mode=0755 tmpfs "$d"; fi
    done
    cd /opt/trial-sandbox
    ulimit -t 20
    ulimit -v 2097152
    ulimit -f 2048
    ulimit -n 64
    ulimit -u 64
    exec setpriv --reuid=65534 --regid=65534 --clear-groups --no-new-privs \
      env -i PATH=/usr/bin:/bin LANG=C.UTF-8 \
      timeout -k 2 20 /usr/bin/python3 -I -S -B sandbox_main.py "$@"
  ' sandbox "$@"
}

sandbox_probe() {     # $1 = folder for the probe's output
  if ! sandbox_exec probe "$SANDBOX_BOX" > "$1/probe.out" 2>&1 || ! grep -qx 'PROBE OK' "$1/probe.out"; then
    echo "STOP sandbox: the sandbox could not be proved on this runner"
    cut -c1-300 "$1/probe.out" || true
    return 1
  fi
  echo "sandbox proved: no network, unprivileged user, empty environment, read-only, private"
}

sandbox_run_tests() { # $1 = folder that holds control/, $2 = folder with candidate.py. Writes $2/tests.json.
  local marker code
  marker="$(openssl rand -hex 16)"
  sudo -n cp "$2/candidate.py" "$SANDBOX_BOX/candidate.py"
  sudo -n chown root:root "$SANDBOX_BOX/candidate.py"
  sudo -n chmod 0644 "$SANDBOX_BOX/candidate.py"
  set +e
  sandbox_exec run "$marker" "$SANDBOX_BOX/candidate.py" "$SANDBOX_BOX/tests.py" \
    > "$2/sandbox.out" 2> "$2/sandbox.err"
  code=$?
  set -e
  /usr/bin/python3 -I "$1/control/checks/controller.py" tests-verdict --marker "$marker" \
    --out "$2/sandbox.out" --exit-code "$code" --candidate "$2/candidate.py" \
    --expectations "$1/control/job/expectations.json" > "$2/tests.json"
}
