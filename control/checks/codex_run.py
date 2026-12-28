#!/usr/bin/env python3
"""Fixed code that starts the builder's software (the pinned Codex client) once, watches it, and
decides whether its one reply may be used.

  prove   before an attempt is counted: run the client, with exactly the settings of the real run
          and a dummy key, against a stand-in on this machine, and read what it sends. Stop unless
          it offers no tool, calls no other address, makes one call, and never tries again.
  build   the real run: one question, one reply as text.

Both use the same function, run_client(). While the client runs, this file reads its JSON event log
and its own request log. A tool, app or web call, a second call to the model, or the time limit
ends it at once. The client runs as a user with no rights, with an empty environment, in an empty
folder, with a private home that is deleted afterwards.
"""
import argparse
import json
import os
import pathlib
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ai_io      # noqa: E402

BOX = pathlib.Path("/opt/trial-builder")
NOBODY = 65534
LOG_CAP = 4000000
EVENTS = {"thread.started", "turn.started", "turn.completed", "turn.failed", "error",
          "item.started", "item.updated", "item.completed"}
ITEMS = {"agent_message", "reasoning", "error"}      # nothing else may ever appear in the event log
PROOF_KEY = "dummy-openai-key-0000--"


def watch(cmd, env, cwd, stdin_path, seconds, user=None):
    """Run the client and read both of its logs as they are written. Returns plain facts."""
    f = {"rc": None, "ended": "", "calls": 0, "answered": 0, "finished": 0, "statuses": [], "words": [],
         "usage": [], "bad_item": "", "out": [], "err": []}
    extra = {"user": user, "group": user, "extra_groups": []} if user is not None else {}
    if os.name == "posix":
        extra["start_new_session"] = True
    with open(stdin_path, "rb") as given:
        p = subprocess.Popen(cmd, env=env, cwd=cwd, stdin=given, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **extra)
    lines = queue.Queue()

    def read(name, stream):
        size = 0
        while True:
            line = stream.readline(LOG_CAP)
            if not line:
                break
            size += len(line)
            lines.put((name, line))
            if size > LOG_CAP:
                lines.put(("flood", b""))
                break
        lines.put(("end", b""))

    for name, stream in (("out", p.stdout), ("err", p.stderr)):
        threading.Thread(target=read, args=(name, stream), daemon=True).start()
    deadline, open_streams = time.monotonic() + seconds, 2
    while open_streams and not f["ended"]:
        try:
            name, line = lines.get(timeout=max(0.01, min(1, deadline - time.monotonic())))
        except queue.Empty:
            if time.monotonic() >= deadline:
                f["ended"] = "time"
            continue
        if name == "end":
            open_streams -= 1
        elif name == "flood":
            f["ended"] = "flood"
        else:
            f[name].append(line)
            (read_event if name == "out" else read_request)(f, line.decode("utf-8", "replace"))
            if time.monotonic() >= deadline:
                f["ended"] = f["ended"] or "time"
    if f["ended"]:
        if os.name == "posix":
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            p.kill()
    try:
        f["rc"] = p.wait(timeout=30)
    except subprocess.TimeoutExpired:
        p.kill()
        f["ended"] = f["ended"] or "time"
    return f


def read_event(f, line):
    """One line of the client's JSON event log."""
    if not line.strip():
        return
    try:
        e = json.loads(line)
        kind = e["type"]
        item = e["item"]["type"] if kind.startswith("item.") else ""
    except (ValueError, KeyError, TypeError, AttributeError):
        f["ended"], f["bad_item"] = f["ended"] or "forbidden", "unreadable_line"
        return
    if kind not in EVENTS or (item and item not in ITEMS):
        f["ended"], f["bad_item"] = f["ended"] or "forbidden", re.sub(r"[^a-z_.]", "", str(item or kind))[:40]
        return
    if kind == "turn.completed":
        f["finished"] += 1
        f["usage"].append(e.get("usage"))
    elif kind == "error":
        f["words"].append(str(e.get("message", "")))
    elif kind == "turn.failed":
        f["words"].append(str((e.get("error") or {}).get("message", "")))


def read_request(f, line):
    """One line of the client's own request log. It writes one line for each call to the model."""
    if 'event.name="codex.api_request"' in line:
        f["calls"] += 1
        status = re.search(r"http\.response\.status_code=([0-9]{3})", line)
        f["statuses"].append(int(status.group(1)) if status else 0)
        said = re.search(r'error\.message="((?:[^"\\]|\\.)*)"', line)
        if said:
            f["words"].append(said.group(1))
        if f["calls"] > 1:
            f["ended"] = f["ended"] or "second"
    elif 'event.name="codex.sse_event"' in line and re.search(r'event\.kind="?response\.completed', line) and "error.message" not in line:
        f["answered"] += 1


def judge(f, reply, key, limits):
    """(reason or '', [the calls as they should be recorded]). Every doubt is a refusal."""
    most, free = ai_io.most(limits, "builder"), ai_io.free(limits, "builder")
    status = f["statuses"][0] if f["statuses"] else 0
    begun = status == 200
    if f["calls"] == 0:
        calls = [most]                       # started, and no answer seen: it may have been charged
    else:
        calls = [free if 400 <= s < 500 else most for s in f["statuses"]]
    if f["answered"] and not f["finished"] and f["calls"] == f["answered"]:
        calls.append(most)                   # its one answer came and it went on: another call may have left
    if f["finished"] == 1 and f["calls"] == 1 and begun:
        calls = [ai_io.exact(limits, "builder", ai_io.openai_usage(f["usage"][0]))]
    words = "\n".join(f["words"])
    low = words.lower()
    if ai_io.holds_key(b"".join(f["out"]) + b"\n" + b"".join(f["err"]), key) or ai_io.holds_key(reply, key):
        return "KEY_IN_REPLY", calls
    if f["ended"] == "forbidden":
        return "FORBIDDEN_TOOL_USED", calls
    if f["calls"] > 1:
        return "SECOND_CALL", calls
    if f["ended"] == "time":
        return ("REPLY_CUT_OFF" if begun else "TIMEOUT"), calls
    if f["ended"] == "flood":
        return "OVERSIZED_REPLY", calls
    if f["rc"] != 0 or f["finished"] != 1:
        if status >= 400:
            return ai_io.reason_of(status, words), calls
        if "max_output_tokens" in low:
            return "REPLY_TOO_LONG", calls
        if "content_filter" in low:
            return "AI_DECLINED", calls
        sent = ai_io.reason_of(0, words)     # a refusal sent after the reply had begun
        if sent:
            return sent, calls
        if f["calls"] == 1 or "stream" in low or "error sending request" in low or "connection" in low:
            return "DROPPED_CONNECTION", calls
        return "CLIENT_FAULT", calls
    if f["calls"] != 1:
        return "CALLS_NOT_COUNTED", calls
    if not reply.strip():
        return "EMPTY_REPLY", calls
    if len(reply) > limits["reply_max_bytes"]:
        return "OVERSIZED_REPLY", calls
    return "", calls


def lay_out(settings, limits, address, seconds):
    """A fresh private home and an empty folder for one run, with the settings filled in."""
    for name in ("home", "empty", "settings"):
        shutil.rmtree(BOX / name, ignore_errors=True)
        (BOX / name).mkdir(parents=True)
    b = limits["builder"]
    values = {"MODEL": b["model"], "EFFORT": b["effort"], "ADDRESS": address, "SETTINGS": str(BOX / "settings"),
              "IDLE_MS": str(1000 * seconds)}
    for name in ("config.toml", "models.json", "instructions.md"):
        text = (pathlib.Path(settings) / name).read_text(encoding="utf-8")
        for k, v in values.items():
            text = text.replace("{{%s}}" % k, v)
        if "{{" in text:
            sys.exit("STOP builder: an unfilled setting remains")
        (BOX / ("home" if name == "config.toml" else "settings") / name).write_text(text, encoding="utf-8")
    for path in (BOX, BOX / "empty", BOX / "settings"):
        path.chmod(0o755)
    os.chown(BOX / "home", NOBODY, NOBODY)
    (BOX / "home").chmod(0o700)
    os.chown(BOX / "home" / "config.toml", NOBODY, NOBODY)


def run_client(client, settings, limits, address, prompt, key, seconds, trap=None):
    """Start the client once. Everything the client can see is set here."""
    lay_out(settings, limits, address, seconds)
    home = BOX / "home"
    env = {"HOME": str(home), "CODEX_HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
           "TRIAL_BUILDER_KEY": key, "RUST_LOG": "error,codex_otel.log_only=info"}
    if trap:      # proof only: any call to another address would come to the stand-in and be seen
        env.update({"HTTPS_PROXY": trap, "HTTP_PROXY": trap, "ALL_PROXY": trap, "NO_PROXY": "127.0.0.1"})
    reply = home / "reply.txt"
    program = BOX / "codex"
    if not program.exists():
        shutil.copyfile(client, program)
        program.chmod(0o755)
    cmd = [str(program), "exec", "--strict-config", "--ephemeral", "--skip-git-repo-check", "--ignore-rules",
           "--sandbox", "read-only", "--json", "--color", "never", "--output-last-message", str(reply), "-"]
    f = watch(cmd, env, str(BOX / "empty"), prompt, seconds, user=NOBODY)
    said = b""
    if reply.is_file() and not reply.is_symlink():
        with open(reply, "rb") as r:
            said = r.read(LOG_CAP)
    why, calls = judge(f, said, key, limits)
    shutil.rmtree(home, ignore_errors=True)
    return f, said, why, calls


def show_log(f, key):
    """The client's last lines, only when it failed, with workflow commands switched off."""
    text = b"".join(f["out"][-10:]) + b"".join(f["err"][-25:])
    if ai_io.holds_key(b"".join(f["out"] + f["err"]), key):
        print("(the client's log held a key, so none of it is shown)")
        return
    token = os.urandom(16).hex()
    print("::stop-commands::" + token)
    for line in text.decode("utf-8", "replace").splitlines()[-35:]:
        print("  | " + "".join(c if " " <= c <= "~" else "?" for c in line)[:600])
    print("::%s::" % token)


def finish(out, reason, calls=None):
    (out / "reason.txt").write_text(("OPENAI_" + reason) if reason else "", encoding="ascii")
    if calls is not None:
        ai_io.write_json(out / "calls.json", calls)
    uid, gid = int(os.environ.get("SUDO_UID", "-1")), int(os.environ.get("SUDO_GID", "-1"))
    for path in out.iterdir():      # hand the results back to the ordinary user of this machine
        os.chown(path, uid, gid)
    if reason:
        print("STOP builder: OPENAI_%s (%s)" % (reason, ai_io.AI_REASONS[reason]))
    sys.exit(1 if reason else 0)


# ---------------------------------------------------------------- the real run

def cmd_build(a):
    limits, out = ai_io.read_json(a.limits), pathlib.Path(a.out)
    key = os.environ.pop("OPENAI_API_KEY", "")
    prompt = pathlib.Path(a.prompt)
    if not key:
        finish(out, "KEY_NOT_SET", [])
    if not ai_io.usable_key(key):
        finish(out, "KEY_NOT_USABLE", [])
    if prompt.stat().st_size > limits["builder"]["prompt_max_bytes"]:
        sys.exit("STOP builder: the assignment is longer than the limit the proof allowed for")
    ai_io.write_json(out / "calls.json", [ai_io.most(limits, "builder")])      # written down before it is made
    b = limits["builder"]
    f, said, why, calls = run_client(a.client, a.settings, limits, b["address"], prompt, key, b["timeout_seconds"])
    if why:
        if why != "KEY_IN_REPLY":
            show_log(f, key)
    else:
        (out / "reply.txt").write_bytes(said)
        print("the builder made one call to the model and returned %d bytes of text" % len(said))
    finish(out, why, calls)


# ---------------------------------------------------------------- the proof before the start

def offered(request):
    """Every tool name in a request, wherever the client puts tools."""
    lists = [request.get("tools") or []]
    for item in request.get("input") if isinstance(request.get("input"), list) else []:
        if isinstance(item, dict):
            lists += [v for k, v in item.items() if k.endswith("tools") and v]
            if item.get("type") not in ("message", None):
                lists.append([{"type": "input item " + str(item.get("type"))}])
    names = []
    for tools in lists:
        for t in tools if isinstance(tools, list) else [tools]:
            names.append(str(t.get("name") or t.get("type") or "unnamed") if isinstance(t, dict) else str(t))
    return [re.sub(r"[^A-Za-z0-9_. -]", "?", n)[:60] for n in names]


def read_proof(seen, limits, prompt):
    """What is wrong with the requests the stand-in saw from a run that should make exactly one call."""
    b = limits["builder"]
    outside = [s for s in seen if (s["method"], s["path"]) != ("POST", "/v1/responses")]
    if outside:
        print("the client also tried: " + ", ".join(re.sub(r"[^A-Za-z0-9_.:/ -]", "?", s["method"] + " " + s["path"])[:120] for s in outside))
        return "OUTSIDE_CALL"
    if len(seen) != 1:
        print("the client made %d calls to the model, not 1" % len(seen))
        return "SECOND_CALL" if len(seen) > 1 else "PROOF_FAILED"
    r = json.loads(seen[0]["body"])
    tools = offered(r)
    print("tools offered to the model: %s" % (", ".join(tools) or "none"))
    if [t for t in tools if t not in b["allowed_tools"]]:
        return "FORBIDDEN_TOOL_OFFERED"
    longest = seen[0]["bytes"] - len(json.dumps(prompt.read_text(encoding="utf-8"))) + 2 * b["prompt_max_bytes"]
    facts = {"model": r.get("model") == b["model"], "effort": (r.get("reasoning") or {}).get("effort") == b["effort"],
             "nothing is stored": r.get("store") is False, "size": longest <= b["request_max_bytes"],
             "the assignment is in it once": seen[0]["body"].count("NO EXTRAS") == 1}
    print("the request: %d bytes; at the longest assignment %d of the %d allowed for" % (seen[0]["bytes"], longest, b["request_max_bytes"]))
    print("parts of the request: " + ", ".join(sorted(r)))
    wrong = [k for k, ok in facts.items() if not ok]
    if wrong:
        print("not as it must be: " + ", ".join(wrong))
        return "PROOF_FAILED"
    return ""


def cmd_prove(a):
    import standin      # the stand-in runs inside this program, on this machine only
    limits, out, prompt = ai_io.read_json(a.limits), pathlib.Path(a.out), pathlib.Path(a.prompt)
    address = "http://127.0.0.1:18180/v1"
    if prompt.stat().st_size > limits["builder"]["prompt_max_bytes"]:
        finish(out, "PROOF_FAILED")
    for play, want in (("correct", ""), ("drop", "DROPPED_CONNECTION"), ("rate-limit", "RATE_LIMIT"), ("fault", "SERVICE_FAULT"),
                       ("drop-midway", "DROPPED_CONNECTION")):
        folder = out / ("seen-" + play)
        shutil.rmtree(folder, ignore_errors=True)
        server = standin.serve(address, a.control, folder)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        f, said, why, calls = run_client(a.client, a.settings, limits, address, prompt, PROOF_KEY + play, 60, trap="http://127.0.0.1:18180")
        server.shutdown()
        server.server_close()
        seen = [ai_io.read_json(p) for p in sorted(folder.glob("request-*.json"))]
        shutil.rmtree(folder, ignore_errors=True)
        wrong = read_proof(seen, limits, prompt)
        if wrong:
            show_log(f, PROOF_KEY + play)
            finish(out, wrong)
        if why != want or (not want and not said.strip()):
            print("the run with the play '%s' ended as %s, not %s" % (play, why or "a reply", want or "a reply"))
            show_log(f, PROOF_KEY + play)
            finish(out, "PROOF_FAILED")
        print("PROVED (%s): one call and no more, no tool, no other address%s" % (play, "" if want else ", key read from its own setting"))
    finish(out, "")


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn, args in (("prove", cmd_prove, ("control",)), ("build", cmd_build, ())):
        sp = sub.add_parser(name)
        for arg in ("limits", "settings", "client", "prompt", "out") + args:
            sp.add_argument("--" + arg, required=True)
        sp.set_defaults(fn=fn)
    a = p.parse_args()
    if os.geteuid() != 0:
        sys.exit("STOP builder: this must start with rights, so that the client can be given none")
    a.fn(a)


if __name__ == "__main__":
    main()
