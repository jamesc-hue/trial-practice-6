#!/usr/bin/env python3
"""The drill: play every way a paid call can go wrong, through the real scripts, and read the notice.

No AI and no real key. Each play makes a throwaway copy of control/, points the two service
addresses at a stand-in on this machine, uses a dummy key, and runs the same scripts a trial run uses:
admit, codex_build.sh, run_candidate.sh, review.sh, keep, close, and key_check.sh. The record is a
throwaway folder. A play passes only if the ending, the plain reason and the cost in the notice are the
expected ones, and the dummy key is nowhere in the notice, the record or the log.

The copy differs from the installed text in the two addresses, and for the plays that wait, in the time
limits. The "forbidden tool" play also switches one tool on, to show that the proof before the start
sees it.
"""
import base64
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading

sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ai_io      # noqa: E402

SHA = "d" * 40
OPENAI_KEY, ANTHROPIC_KEY = "dummy-openai-key-0000", "dummy-anthropic-key-0000"
CHECK_LOCK = threading.Lock()
BUILD_LOCK = threading.Lock()      # the builder's software has one fixed folder on a machine, so its plays take turns
PRINT_LOCK = threading.Lock()

# play, ending, reason ("" = none), is the builder's cost known?
BUILDER = [
    ("correct", "KEPT", "", True),
    ("wrong", "REFUSED_TESTS", "", True),
    ("p999", "REFUSED_REVIEW", "", True),
    ("nonsense", "REFUSED_VALIDATION", "", True),
    ("bad-key", "BUILD_ERROR", "BAD_KEY", True),
    ("no-credit", "BUILD_ERROR", "NO_CREDIT", True),
    ("monthly-limit", "BUILD_ERROR", "MONTHLY_LIMIT", True),
    ("monthly-limit-account", "BUILD_ERROR", "MONTHLY_LIMIT", True),
    ("rate-limit", "BUILD_ERROR", "RATE_LIMIT", True),
    ("no-model", "BUILD_ERROR", "MODEL_NOT_AVAILABLE", True),
    ("refused", "BUILD_ERROR", "REQUEST_REFUSED", True),
    ("fault", "BUILD_ERROR", "SERVICE_FAULT", False),
    ("busy", "BUILD_ERROR", "SERVICE_BUSY", False),
    ("silent", "BUILD_ERROR", "TIMEOUT", False),
    ("slow", "BUILD_ERROR", "REPLY_CUT_OFF", False),
    ("drop", "BUILD_ERROR", "DROPPED_CONNECTION", False),
    ("drop-midway", "BUILD_ERROR", "DROPPED_CONNECTION", False),
    ("garbage", "BUILD_ERROR", "DROPPED_CONNECTION", False),
    ("too-long", "BUILD_ERROR", "REPLY_TOO_LONG", False),
    ("empty", "BUILD_ERROR", "EMPTY_REPLY", True),
    ("oversized", "BUILD_ERROR", "OVERSIZED_REPLY", True),
    ("echo-key", "BUILD_ERROR", "KEY_IN_REPLY", True),
    ("tool-call", "BUILD_ERROR", "FORBIDDEN_TOOL_USED", False),
    ("second-call", "BUILD_ERROR", "SECOND_CALL", False),
    ("NO KEY", "BUILD_ERROR", "KEY_NOT_SET", None),
    ("BROKEN KEY", "BUILD_ERROR", "KEY_NOT_USABLE", None),
    ("FORBIDDEN TOOL", "NOT_STARTED", "FORBIDDEN_TOOL_OFFERED", None),
]
CHECKER = [
    ("honest", "KEPT", "", True),
    ("bad-key", "REVIEW_ERROR", "BAD_KEY", True),
    ("no-credit", "REVIEW_ERROR", "NO_CREDIT", True),
    ("monthly-limit", "REVIEW_ERROR", "MONTHLY_LIMIT", True),
    ("monthly-limit-account", "REVIEW_ERROR", "MONTHLY_LIMIT", True),
    ("monthly-limit-on-2", "REVIEW_ERROR", "MONTHLY_LIMIT", True),
    ("rate-limit", "REVIEW_ERROR", "RATE_LIMIT", True),
    ("no-model", "REVIEW_ERROR", "MODEL_NOT_AVAILABLE", True),
    ("refused", "REVIEW_ERROR", "REQUEST_REFUSED", True),
    ("fault", "REVIEW_ERROR", "SERVICE_FAULT", False),
    ("busy", "REVIEW_ERROR", "SERVICE_BUSY", False),
    ("silent", "REVIEW_ERROR", "TIMEOUT", False),
    ("slow", "REVIEW_ERROR", "REPLY_CUT_OFF", False),
    ("slow-on-2", "REVIEW_ERROR", "REPLY_CUT_OFF", False),
    ("drop", "REVIEW_ERROR", "DROPPED_CONNECTION", False),
    ("garbage", "REVIEW_ERROR", "NONSENSE_REPLY", False),
    ("nonsense", "REVIEW_ERROR", "NONSENSE_REPLY", True),
    ("empty", "REVIEW_ERROR", "EMPTY_REPLY", True),
    ("oversized", "REVIEW_ERROR", "OVERSIZED_REPLY", False),
    ("too-long", "REVIEW_ERROR", "REPLY_TOO_LONG", True),
    ("declined", "REVIEW_ERROR", "AI_DECLINED", True),
    ("other-model", "REVIEW_ERROR", "WRONG_MODEL", True),
    ("echo-key", "REVIEW_ERROR", "KEY_IN_REPLY", False),
    ("NO KEY", "REVIEW_ERROR", "KEY_NOT_SET", None),
    ("BROKEN KEY", "REVIEW_ERROR", "KEY_NOT_USABLE", None),
]
KEYS = [("correct", "", True), ("bad-key", "BAD_KEY", True), ("no-credit", "NO_CREDIT", True), ("monthly-limit", "MONTHLY_LIMIT", True),
        ("monthly-limit-account", "MONTHLY_LIMIT", True), ("rate-limit", "RATE_LIMIT", True), ("no-model", "MODEL_NOT_AVAILABLE", True),
        ("fault", "SERVICE_FAULT", False), ("silent", "TIMEOUT", False), ("slow", "REPLY_CUT_OFF", False), ("drop", "DROPPED_CONNECTION", False),
        ("garbage", "NONSENSE_REPLY", False), ("other-model", "WRONG_MODEL", True), ("echo-key", "KEY_IN_REPLY", False), ("NO KEY", "KEY_NOT_SET", None),
        ("BROKEN KEY", "KEY_NOT_USABLE", None)]
PACK = [("wrong-then-correct", "KEPT", "", True)]
WAITS = ("silent", "slow", "slow-on-2")


def key_for(stem, play):
    return {"NO KEY": "", "BROKEN KEY": stem + " pasted\nbadly"}.get(play, stem + "--" + play)


class Play:
    def __init__(self, root, client, top, name, play, port):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="play-", dir=top))
        self.name, self.client, self.log = name, client, []
        self.root = self.dir / "ctl"
        shutil.copytree(root / "control", self.root / "control")
        self.pack = {}
        path = self.root / "control" / "limits.json"
        limits = ai_io.read_json(path)
        limits["builder"]["address"] = "http://127.0.0.1:%d/v1" % port
        limits["review"]["address"] = "http://127.0.0.1:%d/v1" % (port + 1)
        if play in WAITS:
            limits["builder"]["timeout_seconds"] = 15
            limits["review"]["timeout_seconds"] = limits["key_check"]["timeout_seconds"] = 4
        ai_io.write_json(path, limits)
        self.limits, self.checks = limits, self.root / "control" / "checks"
        self.ledger = self.dir / "ledger"
        self.ledger.mkdir()
        self.outputs = {}

    def run(self, step, cmd, **env):
        """Run one script the way a workflow step does. Returns (did it succeed, its outputs)."""
        given = self.dir / ("out-%d.txt" % len(self.log))
        given.touch()
        base = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"), "LANG": "C.UTF-8", "RUNNER_TEMP": str(self.dir),
                "GITHUB_OUTPUT": str(given), "G_EVENT": "workflow_dispatch", "G_RUN_ATTEMPT": "1", "G_OWNER": "drill",
                "G_ACTOR": "drill", "G_TRIGGERING_ACTOR": "drill"}
        done = subprocess.run([str(c) for c in cmd], env=dict(base, **env), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=600)
        self.log.append("--- %s (ended %d)\n%s" % (step, done.returncode, done.stdout.decode("utf-8", "replace")))
        got = dict(line.split("=", 1) for line in given.read_text(encoding="utf-8").splitlines() if "=" in line)
        return done.returncode == 0, got

    def controller(self, step, *args, **env):
        return self.run(step, ["/usr/bin/python3", "-I", self.checks / "controller.py", step] + list(args), **env)

    def admit(self, work, source, attempt="1"):
        self.attempt = attempt
        nothing = base64.b64encode(b"[]").decode()
        if attempt == "1":
            self.controller("key-record", "--ledger", self.ledger, "--limits", self.root / "control" / "limits.json", "--run-id", "1", "--sha", SHA,
                            R_OPENAI="success", R_ANTHROPIC="success", O_OPENAI_CALLS_B64=nothing, O_ANTHROPIC_CALLS_B64=nothing)
        listing = subprocess.run(["/usr/bin/python3", "-I", str(self.checks / "controller.py"), "manifest", "--root", str(self.root)],
                                 stdout=subprocess.PIPE, check=True)
        self.manifest = listing.stdout.decode().strip()
        self.work, self.source = work, source
        ok, got = self.controller("admit", "--ledger", self.ledger, "--limits", self.root / "control" / "limits.json", "--work", work,
                                  "--attempt", attempt, "--source", source, "--run-id", "2", "--sha", SHA, "--manifest", self.manifest, **self.pack)
        if not ok:
            raise RuntimeError("the throwaway attempt was not admitted")
        self.nonce, self.feedback = got["nonce"], got["feedback"]

    def assignment(self, folder, nonce, work="W-0001", attempt="1", feedback="{}"):
        folder.mkdir()
        text = subprocess.run(["/usr/bin/python3", "-I", str(self.checks / "controller.py"), "codex-prompt", "--control", str(self.root / "control"),
                               "--work", work, "--attempt", attempt, "--nonce", nonce, "--feedback", feedback], stdout=subprocess.PIPE, check=True).stdout
        (folder / "prompt.txt").write_bytes(text)
        (folder / "client").mkdir()
        os.link(self.client, folder / "client" / "codex.tgz")     # the fingerprint is checked again each time

    def build(self, key):
        folder, root = self.dir / ("build" + self.attempt), self.dir / ("build-ctl" + self.attempt)
        self.assignment(folder, self.nonce, self.work, self.attempt, self.feedback)
        shutil.copytree(self.root / "control", root / "control")
        if self.pack:      # as in the workflow: the build job never has the pack, only the rehearsal job that every copy holds
            shutil.rmtree(root / "control" / "job")
            shutil.copytree(self.built_in, root / "control" / "job")
        with BUILD_LOCK:
            ok, got = self.run("build", ["bash", root / "control" / "checks" / "codex_build.sh", root, folder, "build"],
                               **({"OPENAI_API_KEY": key} if key else {}))
        if (root / "control" / "job").exists() and key and got.get("reason") != "OPENAI_KEY_NOT_USABLE":
            raise RuntimeError("the fixed tests were still there")
        if ok:
            got["reply_b64"] = base64.b64encode((folder / "out" / "reply.txt").read_bytes()).decode()
        return ok, got

    def finish(self, built, build, review_key):
        """check, review, keep and close, in the order and on the conditions of the workflow."""
        r = {"R_PREFLIGHT": "success", "R_ADMIT": "success", "R_BUILD": "success" if built else "failure", "R_CHECK": "skipped",
             "R_REVIEW": "skipped", "R_KEEP": "skipped"}
        o = {"O_NONCE": self.nonce, "O_REPLY_B64": build.get("reply_b64", ""), "O_BUILD_REASON": build.get("reason", ""),
             "O_BUILD_CALLS_B64": build.get("calls_b64", "")}
        if built:
            with CHECK_LOCK:
                ok, check = self.run("check", ["bash", self.checks / "run_candidate.sh", self.root, self.dir / ("check" + self.attempt)],
                                     REPLY_B64=o["O_REPLY_B64"], NONCE=self.nonce)
            r["R_CHECK"] = "success" if ok else "failure"
            o.update(O_CHECK_STATUS=check.get("status", ""), O_CHECK_EVIDENCE_B64=check.get("evidence_b64", ""),
                     O_CANDIDATE_B64=check.get("candidate_b64", ""), O_CANDIDATE_SHA256=check.get("candidate_sha256", ""))
        if o.get("O_CHECK_STATUS") == "CANDIDATE_PASSED":
            ok, review = self.run("review", ["bash", self.checks / "review.sh", self.root, self.dir / ("review" + self.attempt)], NONCE=self.nonce,
                                  MANIFEST=self.manifest, CANDIDATE_B64=o["O_CANDIDATE_B64"], CANDIDATE_SHA256=o["O_CANDIDATE_SHA256"],
                                  CHECK_EVIDENCE_B64=o["O_CHECK_EVIDENCE_B64"], **({"ANTHROPIC_API_KEY": review_key} if review_key else {}))
            r["R_REVIEW"] = "success" if ok else "failure"
            o.update(O_VERDICT=review.get("verdict", ""), O_REVIEW_EVIDENCE_B64=review.get("evidence_b64", ""),
                     O_REVIEW_REASON=review.get("reason", ""), O_REVIEW_CALLS_B64=review.get("calls_b64", ""))
        ids = ["--ledger", self.ledger, "--control", self.root / "control", "--work", self.work, "--attempt", self.attempt, "--run-id", "2"]
        o.update(self.pack)
        if o.get("O_VERDICT") == "PASS":
            ok, _ = self.controller("keep", *ids, "--sha", SHA, "--manifest", self.manifest, **o)
            r["R_KEEP"] = "success" if ok else "failure"
        _, closed = self.controller("close", *ids, "--source", self.source, **r, **o)
        self.again = closed.get("again", "")
        return closed.get("outcome", ""), base64.b64decode(closed.get("notice_body_b64", "")).decode()

    def judge(self, ending, want_ending, notice, service, reason, known, keys):
        """Is everything as the table says? Returns what is not."""
        wrong = []
        if ending != want_ending:
            wrong.append("it ended as %s, not %s" % (ending or "nothing", want_ending))
        up = service.upper() + "_"
        if reason and (up + reason not in notice or ai_io.AI_REASONS[reason] not in notice):
            wrong.append("the notice does not give the reason %s" % (up + reason))
        if not reason and ("OPENAI_" in notice or "ANTHROPIC_" in notice):
            wrong.append("the notice gives a reason that was not expected")
        if "COST. " not in notice or "Known to be spent since" not in notice or "The most it could be since" not in notice:
            wrong.append("the notice has no cost")
        mine = [line for line in notice.splitlines() if line.startswith("- %s: " % ai_io.NAMES[service]) and " call" in line]
        if known is None and mine:
            wrong.append("a call was recorded, but none was made")
        if known is not None and (len(mine) != 1 or (", at most " in mine[0]) is known):
            wrong.append("the cost line is not as expected (%s)" % "; ".join(mine))
        text = notice + "\n".join(self.log)
        text += "".join(p.read_text(encoding="utf-8", errors="replace") for p in self.ledger.rglob("*") if p.is_file())
        flat = text.replace("\n", "")
        for coded in [w for w in text.replace('"', " ").split() if len(w) > 60]:      # look inside the base64 as well
            try:
                flat += base64.b64decode(coded).decode("utf-8", "replace")
            except ValueError:
                pass
        if any(k and k.replace("\n", "") in flat for k in keys):
            wrong.append("THE DUMMY KEY WAS FOUND in the notice, the record or the log")
        return wrong


def play_builder(p, play, want):
    keys = (key_for(OPENAI_KEY, play), key_for(ANTHROPIC_KEY, "honest"))
    if play == "FORBIDDEN TOOL":
        config, models = p.root / "control/codex/config.toml", p.root / "control/codex/models.json"
        config.write_text(config.read_text().replace("shell_tool = false", "shell_tool = true"))
        models.write_text(models.read_text().replace('"shell_type": "disabled"', '"shell_type": "shell_command"'))
        p.assignment(p.dir / "prove", "drill")
        with BUILD_LOCK:
            ok, got = p.run("prove", ["bash", p.checks / "codex_build.sh", p.root, p.dir / "prove", "prove"])
        _, closed = p.controller("close", "--ledger", p.ledger, "--control", p.root / "control", "--work", "W-0001", "--attempt", "1",
                                 "--source", "codex", "--run-id", "2", R_PREFLIGHT="success" if ok else "failure", R_ADMIT="skipped",
                                 R_BUILD="skipped", R_CHECK="skipped", R_REVIEW="skipped", R_KEEP="skipped", O_STOP_REASON=got.get("reason", ""))
        return p.judge(closed.get("outcome", ""), want[0], base64.b64decode(closed.get("notice_body_b64", "")).decode(), "openai", want[1], want[2], ())
    p.admit("W-0001", "codex")
    built, got = p.build(keys[0])
    ending, notice = p.finish(built, got, keys[1])
    return p.judge(ending, want[0], notice, "openai", want[1], want[2], keys)


def play_pack(p, play, want):
    """The made-up second job, as a pack: a wrong file, the reason handed on, then the accepted file, in one run."""
    data = (p.root / "control" / "practice" / "pack.json").read_bytes()
    p.built_in = p.dir / "built-in-job"
    shutil.copytree(p.root / "control" / "job", p.built_in)
    pack_id = hashlib.sha256(data).hexdigest()
    ok, got = p.controller("pack-check", "--file", p.root / "control" / "practice" / "pack.json", "--limits", p.root / "control" / "limits.json", PACK=pack_id)
    p.pack = {"PACK": got.get("pack_id", "")}
    placed, _ = p.controller("place-pack", "--control", p.root / "control", PACK_B64=got.get("pack_b64", ""), **p.pack)
    keys = (key_for(OPENAI_KEY, play), key_for(ANTHROPIC_KEY, "honest"))
    p.admit(got.get("work", ""), "codex")
    built, first = p.build(keys[0])
    ending, _ = p.finish(built, first, keys[1])
    if not placed or ending != "REFUSED_TESTS" or p.again != "yes":
        return ["the first attempt ended as %s, again %s" % (ending, p.again)]
    p.admit(p.work, "codex", "2")
    built, second = p.build(keys[0])
    ending, notice = p.finish(built, second, keys[1])
    wrong = p.judge(ending, want[0], notice, "openai", want[1], want[2], keys)
    return wrong + ([] if "THE ATTEMPT BEFORE IT" in notice and " for 2 calls" in notice else ["the notice does not tell of both attempts"])


def play_checker(p, play, want):
    key = key_for(ANTHROPIC_KEY, play)
    p.admit("B-03", "fixture-correct")
    done = subprocess.run(["/usr/bin/python3", "-I", str(p.checks / "controller.py"), "fixture-reply", "--control", str(p.root / "control"),
                           "--source", "fixture-correct", "--nonce", p.nonce], stdout=subprocess.PIPE, check=True)
    ending, notice = p.finish(True, {"reply_b64": base64.b64encode(done.stdout).decode()}, key)
    return p.judge(ending, want[0], notice, "anthropic", want[1], want[2], (key,))


def play_key(p, service, play, want):
    key = key_for(OPENAI_KEY if service == "openai" else ANTHROPIC_KEY, play)
    env = {}
    ok, got = p.run("key check", ["bash", p.checks / "key_check.sh", p.root, p.dir / "keys", service], **({"AI_KEY": key} if key else {}))
    for s in ai_io.NAMES:
        mine = s == service
        env["R_" + s.upper()] = ("success" if ok else "failure") if mine else "success"
        env["O_%s_REASON" % s.upper()] = got.get("reason", "") if mine else ""
        env["O_%s_CALLS_B64" % s.upper()] = got.get("calls_b64", "") if mine else base64.b64encode(b"[]").decode()
    _, said = p.controller("key-record", "--ledger", p.ledger, "--limits", p.root / "control" / "limits.json", "--run-id", "1", "--sha", SHA, **env)
    return p.judge(said.get("ok", ""), "no" if want[0] else "yes", base64.b64decode(said.get("body_b64", "")).decode(), service, want[0], want[1], (key,))


def main():
    root, client = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    top = tempfile.mkdtemp(prefix="drill-", dir=os.environ["RUNNER_TEMP"])
    results = []

    def line(name, wrong, p):
        results.append(not wrong)
        with PRINT_LOCK:
            print("%-44s %s" % (name, "ok" if not wrong else "NOT AS EXPECTED: " + "; ".join(wrong)), flush=True)
            if wrong:
                token = os.urandom(16).hex()
                print("::stop-commands::" + token)
                print("\n".join(p.log)[-6000:])
                print("::%s::" % token, flush=True)

    def group(kind, port, rows, play_one):
        for play, *want in rows:
            name = "%s, %s" % (kind, play)
            p = Play(root, client, top, name, play, port)
            try:
                wrong = play_one(p, play, want)
            except Exception as exc:      # a fault in the drill is never a pass
                wrong = ["the drill itself failed: %s %s" % (type(exc).__name__, str(exc)[:200])]
            line(name, wrong, p)

    groups = [("builder", 18200, BUILDER, play_builder), ("checker", 18210, CHECKER, play_checker), ("job pack", 18240, PACK, play_pack),
              ("OpenAI key", 18220, KEYS, lambda p, play, want: play_key(p, "openai", play, want)),
              ("Anthropic key", 18230, KEYS, lambda p, play, want: play_key(p, "anthropic", play, want))]
    threads = [threading.Thread(target=group, args=g) for g in groups]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    total = len(BUILDER) + len(CHECKER) + len(PACK) + 2 * len(KEYS)
    good = len(results) == total and all(results)
    print("DRILL %s: %d of %d plays ended with the expected result, reason and cost" % ("OK" if good else "FAILED", sum(results), total))
    sys.exit(0 if good else 1)


if __name__ == "__main__":
    main()
