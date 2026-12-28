#!/usr/bin/env python3
"""Fixed test runner. This file runs INSIDE the sandbox, next to the untrusted candidate.

  probe <box>                          prove the sandbox properties, or exit non-zero
  run <marker> <candidate> <tests>     run the fixed tests against one candidate file

Every result line starts with a random marker chosen outside the sandbox, so a candidate
cannot forge a result line.
"""
import importlib.util
import os
import socket
import sys


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def probe(box):
    problems = []
    if os.geteuid() != 65534 or os.getuid() != 65534:
        problems.append("not running as the unprivileged user")
    if set(os.environ) - {"PATH", "LANG", "LC_CTYPE"}:
        problems.append("unexpected environment variables")
    try:
        socket.create_connection(("1.1.1.1", 443), timeout=3).close()
        problems.append("the network is reachable")
    except OSError:
        pass
    try:
        with open(os.path.join(box, "write-test"), "w") as f:
            f.write("x")
        problems.append("the sandbox folder is writable")
    except OSError:
        pass
    for hidden in ("/home", "/root", "/tmp", "/mnt", "/run", "/var/tmp", "/dev/shm"):
        try:
            if os.listdir(hidden):
                problems.append(hidden + " is not empty")
        except OSError:
            pass
    if os.getpid() > 64:
        problems.append("other processes may be visible")
    if problems:
        print("PROBE FAILED: " + "; ".join(problems))
        return 1
    print("PROBE OK")
    return 0


def run(marker, candidate_path, tests_path):
    tests = load("fixed_tests", tests_path)
    try:
        candidate = load("candidate", candidate_path)
    except BaseException as exc:
        print("%s LOAD FAIL:%s" % (marker, type(exc).__name__), flush=True)
        print("%s DONE 0" % marker, flush=True)
        return 0
    count = 0
    for test_id in tests.ORDER:
        fn = getattr(tests, "t" + test_id[1:])
        try:
            fn(candidate)
            result = "PASS"
        except BaseException as exc:
            result = "FAIL:" + type(exc).__name__
        print("%s %s %s" % (marker, test_id, result), flush=True)
        count += 1
    print("%s DONE %d" % (marker, count), flush=True)
    return 0


def main():
    if sys.version_info[:2] != (3, 12):
        sys.exit("STOP sandbox: this check needs Python 3.12")
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "probe" and len(sys.argv) == 3:
        sys.exit(probe(sys.argv[2]))
    if mode == "run" and len(sys.argv) == 5:
        sys.exit(run(sys.argv[2], sys.argv[3], sys.argv[4]))
    sys.exit("usage: sandbox_main.py probe <box> | run <marker> <candidate> <tests>")


if __name__ == "__main__":
    main()
