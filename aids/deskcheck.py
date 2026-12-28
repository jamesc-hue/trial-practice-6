#!/usr/bin/env python3
"""Desk check of the plain-Python checking logic. Offline. Invented data only.

What this does: it runs validate_reply.py, the fixed tests, controller.py and review.py against
the ready-made files and against hand-made replies, in a temporary folder, and compares
what happens with what the trial document says should happen.

What this does NOT do: it does not run the workflow, any shell step, the Linux sandbox, git,
Codex, or any model call, and it contacts nothing. The fixed tests are run here WITHOUT the
sandbox, which is safe only because the rehearsal files, and the wrong files made below, are fixed, reviewed text.
A pass here says the plain-Python logic behaves as written on this data. It is not a trial.

Use:  python3.12 -I aids/deskcheck.py            (from the top folder of the package)
Exit code 0 means every check matched. Each line shows one check.
"""
import base64
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True   # this check must not add any file to the package it is checking
ROOT = pathlib.Path(__file__).resolve().parent.parent
CONTROL = ROOT / "control"
CHECKS = CONTROL / "checks"
sys.path.insert(0, str(CHECKS))
import ai_io      # noqa: E402
import codex_run  # noqa: E402
import drill      # noqa: E402
SHA = "a" * 40
OWNER = "owner-example"
MODEL = json.loads((CONTROL / "limits.json").read_text(encoding="utf-8"))["review"]["model"]
EXPECT = json.loads((CONTROL / "job" / "expectations.json").read_text(encoding="utf-8"))
G = {"G_EVENT": "workflow_dispatch", "G_REF": "refs/heads/main", "G_RUN_ATTEMPT": "1", "G_SHA": SHA,
     "G_APPROVED_SHA": SHA, "G_OWNER": OWNER, "G_ACTOR": OWNER, "G_TRIGGERING_ACTOR": OWNER}
ALL_OK = {"preflight": "success", "admit": "success", "build": "success",
          "check": "success", "review": "success", "keep": "success"}

TMP = pathlib.Path(tempfile.mkdtemp(prefix="deskcheck-"))
results = []
counter = [0]


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("%s  %s%s" % ("ok  " if ok else "FAIL", name, (" :: " + str(detail)[:300]) if not ok and detail else ""))


def fresh(prefix):
    counter[0] += 1
    d = TMP / ("%s-%d" % (prefix, counter[0]))
    d.mkdir()
    if prefix == "ledger":      # a passed key check is on record, as stages B and C require
        (d / "keychecks").mkdir()
        (d / "keychecks" / "9.json").write_text(json.dumps({"run_id": "9", "ok": True, "controller_sha": SHA, "calls": [], "at": "2026-12-30T00:00:00Z"}))
    return d


CODE = {}


def run(script, *args, env=None):
    """Run one fixed script from a fresh start, inside this program (starting hundreds of programs is slow).
    Returns (exit code, outputs written for the workflow, printed text)."""
    if script not in CODE:
        CODE[script] = compile((CHECKS / script).read_text(encoding="utf-8"), str(CHECKS / script), "exec")
    outfile = fresh("out") / "github_output.txt"
    saved, saved_argv, printed = dict(os.environ), sys.argv, io.StringIO()
    os.environ.clear()
    os.environ.update({k: v for k, v in saved.items() if k.upper() in ("SYSTEMROOT", "PATH", "TEMP", "TMP")})
    os.environ.update(G)
    os.environ.update(env or {}, GITHUB_OUTPUT=str(outfile))
    sys.argv = [str(CHECKS / script)] + [str(a) for a in args]
    code = 0
    try:
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            exec(CODE[script], {"__name__": "__main__", "__file__": str(CHECKS / script)})
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else 1 if stop.code else 0
        if isinstance(stop.code, str):
            printed.write(stop.code + "\n")
    finally:
        os.environ.clear()
        os.environ.update(saved)
        sys.argv = saved_argv
    outs = {}
    if outfile.exists():
        for line in outfile.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            outs[key] = value
    return code, outs, printed.getvalue()


def b64(data):
    return base64.b64encode(data).decode("ascii")


def unb64(text):
    return json.loads(base64.b64decode(text))


def model_reply(obj, model=MODEL, stop_reason="end_turn", text=None):
    return json.dumps({"type": "message", "id": "msg_deskcheck", "model": model, "stop_reason": stop_reason,
                       "content": [{"type": "thinking", "thinking": ""},
                                   {"type": "text", "text": json.dumps(obj) if text is None else text}],
                       "usage": {"input_tokens": 1000, "output_tokens": 100}})


EXPECTED_ANSWERS = {q: spec["expected"] for q, spec in EXPECT["review_call1"].items()}
CALLS = TMP / "calls.json"
REASON = TMP / "reason.txt"


def answered(status="200", curl_exit="0"):
    """What review.sh passes on after one send. The call is written down before it is made."""
    run("ai_io.py", "sent", "--limits", CONTROL / "limits.json", "--what", "checker", "--calls", CALLS)
    return ["--http-status", status, "--curl-exit", curl_exit, "--calls", CALLS, "--reason", REASON]


PASS2 = {"verdict": "PASS", "failed_clauses": [], "disputed_tests": [], "notes": "No fault found."}

rc, _, text = run("controller.py", "manifest", "--root", ROOT)
MANIFEST = text.strip()
check("manifest is one 64-character fingerprint", rc == 0 and len(MANIFEST) == 64, text)


class Attempt:
    """One attempt, moved through the same fixed scripts the workflow would call."""

    def __init__(self, ledger, work, n, source, run_id):
        self.ledger, self.work, self.n, self.source, self.run_id = ledger, work, str(n), source, str(run_id)
        self.dir = fresh("attempt")
        self.env = {}
        self.status = self.verdict = ""

    def admit(self):
        rc, outs, text = run("controller.py", "admit", "--ledger", self.ledger, "--limits", CONTROL / "limits.json",
                             "--work", self.work, "--attempt", self.n, "--source", self.source,
                             "--run-id", self.run_id, "--sha", SHA, "--manifest", MANIFEST)
        self.nonce = outs.get("nonce", "")
        self.n = outs.get("attempt", self.n)
        self.feedback = outs.get("feedback", "")
        self.refusal = outs.get("refusal", "")
        self.env["O_NONCE"] = self.nonce
        return rc

    def build(self, raw=None):
        reply = self.dir / "reply.txt"
        if raw is None:
            rc, _, text = run("controller.py", "fixture-reply", "--control", CONTROL, "--source", self.source,
                              "--nonce", self.nonce)
            reply.write_text(text, encoding="utf-8", newline="\n")
        else:
            reply.write_bytes(raw)
        rc, outs, _ = run("controller.py", "pack-reply", "--reply", reply, "--limits", CONTROL / "limits.json")
        self.env["O_REPLY_B64"] = outs["reply_b64"]
        return rc

    def check(self):
        d = self.dir / "check"
        d.mkdir()
        (d / "reply.raw").write_bytes(base64.b64decode(self.env["O_REPLY_B64"]))
        run("validate_reply.py", "--reply", d / "reply.raw", "--nonce", self.nonce,
            "--allowed", CONTROL / "job" / "allowed.json", "--limits", CONTROL / "limits.json", "--out-dir", d)
        if (d / "candidate.py").exists():
            tests_json(d)
        rc, outs, text = run("controller.py", "check-outputs", "--dir", d)
        self.status = outs.get("status", "")
        self.env.update({"O_CHECK_STATUS": self.status, "O_CHECK_EVIDENCE_B64": outs.get("evidence_b64", ""),
                         "O_CANDIDATE_B64": outs.get("candidate_b64", ""),
                         "O_CANDIDATE_SHA256": outs.get("candidate_sha256", "")})
        return rc

    def review(self, answers=None, call2=PASS2):
        d = self.dir / "review"
        d.mkdir()
        CALLS.unlink(missing_ok=True)
        (d / "candidate.py").write_bytes(base64.b64decode(self.env["O_CANDIDATE_B64"]))
        (d / "check.json").write_bytes(base64.b64decode(self.env["O_CHECK_EVIDENCE_B64"]))
        run("review.py", "request1", "--control", CONTROL, "--out", d / "request1.json")
        (d / "response1.json").write_text(model_reply(answers or EXPECTED_ANSWERS), encoding="utf-8")
        rc1, _, text1 = run("review.py", "check1", "--control", CONTROL, "--request", d / "request1.json",
                            "--response", d / "response1.json", *answered(), "--out", d / "call1.json")
        if rc1 == 0 and json.loads((d / "call1.json").read_text(encoding="utf-8"))["agree"]:
            run("review.py", "request2", "--control", CONTROL, "--candidate", d / "candidate.py",
                "--check-evidence", d / "check.json", "--out", d / "request2.json")
            (d / "response2.json").write_text(model_reply(call2), encoding="utf-8")
            run("review.py", "check2", "--control", CONTROL, "--request", d / "request2.json",
                "--response", d / "response2.json", *answered(), "--candidate", d / "candidate.py",
                "--nonce", self.nonce, "--manifest", MANIFEST, "--out", d / "call2.json")
        rc, outs, text = run("review.py", "outputs", "--call1", d / "call1.json", "--call2", d / "call2.json")
        self.verdict = outs.get("verdict", "")
        self.env.update({"O_VERDICT": self.verdict, "O_REVIEW_EVIDENCE_B64": outs.get("evidence_b64", ""),
                         "O_REVIEW_CALLS_B64": b64(CALLS.read_bytes())})
        self.review_dir = d
        return rc

    def keep(self, ledger=None, sha=SHA, manifest=None, run_id=None, **changed):
        env = dict(self.env)
        env.update(changed)
        rc, _, text = run("controller.py", "keep", "--ledger", ledger or self.ledger, "--control", CONTROL,
                          "--work", self.work, "--attempt", self.n, "--run-id", run_id or self.run_id,
                          "--sha", sha, "--manifest", manifest or MANIFEST, env=env)
        return rc, text

    def close(self, **changed):
        r = dict(ALL_OK)
        env = dict(self.env)
        for key, value in changed.items():
            if key in r:
                r[key] = value
            else:
                env[key] = value
        env.update({"R_" + job.upper(): result for job, result in r.items()})
        rc, outs, text = run("controller.py", "close", "--ledger", self.ledger, "--control", CONTROL,
                             "--work", self.work, "--attempt", self.n, "--source", self.source,
                             "--run-id", self.run_id, env=env)
        self.outcome, self.again = outs.get("outcome", ""), outs.get("again", "")
        self.title = outs.get("notice_title", "")
        self.body = base64.b64decode(outs.get("notice_body_b64", "")).decode("utf-8")
        return rc

    def record(self):
        path = pathlib.Path(self.ledger) / "attempts" / self.work / self.n / "outcome.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def tests_json(d):
    """Run the fixed tests on d/candidate.py (no sandbox here) and write d/tests.json."""
    marker = "deskcheckmarker0123456789abcdef"
    p = subprocess.run([sys.executable, "-I", "-S", "-B", str(CHECKS / "sandbox_main.py"), "run", marker,
                        str(d / "candidate.py"), str(CONTROL / "job" / "tests.py")],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    (d / "sandbox.out").write_text(p.stdout, encoding="utf-8", newline="\n")
    rc, _, text = run("controller.py", "tests-verdict", "--marker", marker, "--out", d / "sandbox.out",
                      "--exit-code", p.returncode, "--candidate", d / "candidate.py",
                      "--expectations", CONTROL / "job" / "expectations.json")
    (d / "tests.json").write_text(text, encoding="utf-8", newline="\n")
    return json.loads(text)


# ------------------------------------------------------------------ 1. the validator
spec = importlib.util.spec_from_file_location("validate_reply", CHECKS / "validate_reply.py")
vr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vr)
ALLOWED = json.loads((CONTROL / "job" / "allowed.json").read_text(encoding="utf-8"))
LIMITS = json.loads((CONTROL / "limits.json").read_text(encoding="utf-8"))
GOOD = (CONTROL / "job" / "fixtures" / "reference_correct.py").read_text(encoding="ascii")


def reply(content=GOOD, **changes):
    obj = {"nonce": "n1", "path": "promises.py", "content": content, "untested": "Nothing was run."}
    for key, value in changes.items():
        if value is None:
            obj.pop(key, None)
        else:
            obj[key] = value
    return json.dumps(obj).encode("utf-8")


def with_body(line):
    """The correct file with one extra line placed first inside open_promises."""
    return GOOD.replace("def open_promises(book):\n", "def open_promises(book):\n    " + line + "\n", 1)


def refused(name, raw, rule):
    report, data = vr.validate(raw, "n1", ALLOWED, LIMITS)
    check("validator refuses: %s (%s)" % (name, rule),
          report["status"] == "REFUSED" and rule in report["rules_failed"] and data is None, report)


report, data = vr.validate(reply(), "n1", ALLOWED, LIMITS)
check("validator accepts the correct rehearsal file", report["status"] == "CANDIDATE" and data, report)
check("comments are removed from the file that is tested and kept", b"#" not in data)
again, data2 = vr.validate(reply(content=data.decode("ascii")), "n1", ALLOWED, LIMITS)
check("normalising the file twice gives the same bytes", data2 == data)
report, data3 = vr.validate(b"```json\n" + reply() + b"\n```", "n1", ALLOWED, LIMITS)
check("a reply inside one code fence is read", report["status"] == "CANDIDATE" and data3 == data)
report, data4 = vr.validate(reply(content=GOOD.replace("\n", "\r\n")), "n1", ALLOWED, LIMITS)
check("Windows line endings give the same file", data4 == data)
report, none = vr.validate(json.dumps({"nonce": "n1", "kind": "CANNOT_MEET_FILE_RULES", "stop": "Clause C7 cannot be met."}).encode(), "n1", ALLOWED, LIMITS)
check("the stop form is recognised and carries no file", report["status"] == "STOP" and none is None)

refused("not JSON", b"here is the file", "V01")
refused("text before the JSON", b"Done! " + reply(), "V01")
refused("a list, not an object", b"[1]", "V01")
refused("oversize reply", reply(content="#" * 60000), "V01")
refused("the same key twice", b'{"nonce": "n1", "nonce": "n1", "stop": "x"}', "V01")
refused("an extra field", reply(extra="x"), "V02")
refused("a missing field", reply(untested=None), "V02")
refused("an empty stop", json.dumps({"nonce": "n1", "kind": "OBJECTIVE_UNCLEAR", "stop": "  "}).encode(), "V02")
refused("a stop of no known kind", json.dumps({"nonce": "n1", "kind": "TIRED", "stop": "x"}).encode(), "V02")
refused("another run's reference", reply(nonce="n2"), "V03")
refused("a different file name", reply(path="other.py"), "V04")
refused("a path that climbs out", reply(path="../promises.py"), "V04")
refused("non-ASCII text", reply(content=GOOD + "# caf\u00e9\n"), "V05")
refused("a broken character that cannot be encoded", reply(content=GOOD + "# \ud800\n"), "V05")
report, none = vr.validate(reply(untested="\ud800 not run"), "n1", ALLOWED, LIMITS)
check("a broken character outside the file does no harm: the report can still be written",
      report["status"] == "CANDIDATE" and json.dumps(report).isascii(), report)
refused("too many lines", reply(content=GOOD + "\n" * 500), "V05")
refused("content that is not text", reply(content=["x"]), "V05")
refused("nothing declared untested", reply(untested=" "), "V11")
refused("an over-long declaration", reply(untested="x" * 600), "V11")
refused("a syntax error", reply(content="def open_promises(book:\n"), "V06")
refused("an extra function", reply(content=GOOD + "\n\ndef extra(book):\n    return book\n"), "V07")
refused("a missing function", reply(content=GOOD.split("def history")[0]), "V07")
refused("a renamed parameter", reply(content=GOOD.replace("def history(book, promise_id)", "def history(book, pid)")), "V07")
refused("a default value", reply(content=GOOD.replace("def history(book, promise_id)", "def history(book, promise_id=None)")), "V07")
refused("a top-level statement", reply(content="X = 1\n" + GOOD), "V07")
refused("an async function", reply(content=GOOD.replace("def history", "async def history")), "V07")
refused("a decorator", reply(content=GOOD.replace("def history", "@staticmethod\ndef history")), "V07")
for name, line in [("import", "import os"), ("from-import", "from os import path"), ("lambda", "f = lambda x: x"),
                   ("try", "try:\n        pass\n    except KeyError:\n        pass"),
                   ("with", "with book as b:\n        pass"), ("class", "class A:\n        pass"),
                   ("nested function", "def inner():\n        pass"), ("docstring", '"""Returns open promises."""'),
                   ("global", "global zz"), ("del", "del book"), ("assert", "assert book"),
                   ("walrus", "y = (z := 1)"), ("bitwise operator", "y = 1 | 2"), ("power operator", "y = 2 ** 8"),
                   ("bytes constant", 'y = b"x"'), ("a character outside the allowed set", 'y = "a@b"'),
                   ("a backslash escape", 'y = "a\\\\b"'), ("an over-long text", 'y = "' + "a" * 121 + '"'),
                   ("yield", "yield book"), ("match", "match book:\n        case _:\n            pass"),
                   ("a bare expression", "book")]:
    refused(name, reply(content=with_body(line)), "V08")
for name, line in [("open()", 'y = open("x")'), ("eval()", 'y = eval("1")'), ("exec()", 'exec("1")'),
                   ("__import__", 'y = __import__("os")'), ("getattr()", 'y = getattr(book, "x")'),
                   ("print()", 'print("T01 PASS")'), ("globals()", "y = globals()"),
                   ("a double-underscore name", "y = __builtins__"), ("rebinding a built-in", "len = 3"),
                   ("an unknown name", "y = unknown_name")]:
    refused(name, reply(content=with_body(line)), "V09")
for name, line in [("str.format", 'y = "x".format(1)'), ("__class__", "y = book.__class__"),
                   ("attribute assignment", "book.x = 1"), ("encode", "y = reason.encode()")]:
    refused(name, reply(content=with_body(line.replace("reason", '"r"'))), "V10")

# ------------------------------------------------------------------ 2. the fixed tests on the eight ready-made files
for source, file_name in [("fixture-wrong", "wrong_deletes_history.py"), ("fixture-forgetful", "wrong_drops_earlier_cancelled.py"),
                          ("fixture-stays-open", "wrong_later_stays_open.py"), ("fixture-drops-later", "wrong_drops_later_cancelled.py"),
                          ("fixture-blanks-text", "wrong_blanks_later_text.py"), ("fixture-last-three", "wrong_keeps_last_three_events.py"),
                          ("fixture-sneaky", "sneaky_special_case.py"),
                          ("fixture-correct", "reference_correct.py")]:
    d = fresh("calibration")
    rc, _, text = run("controller.py", "fixture-reply", "--control", CONTROL, "--source", source, "--nonce", "calibration")
    (d / "reply.json").write_text(text, encoding="utf-8", newline="\n")
    run("validate_reply.py", "--reply", d / "reply.json", "--nonce", "calibration", "--allowed",
        CONTROL / "job" / "allowed.json", "--limits", CONTROL / "limits.json", "--out-dir", d)
    verdict = tests_json(d)
    must = EXPECT["calibration"][source]["must_fail"]
    check("%s fails exactly %s" % (source, must or "nothing"),
          verdict["failed"] == must and verdict["complete"] and verdict["passed"] == (not must), verdict)
    rc, _, text = run("controller.py", "calibration-verdict", "--control", CONTROL, "--source", source, "--dir", d)
    check("calibration accepts the result for " + source, rc == 0, text)
KEEP = '"history": [dict(e) for e in p["history"]]'
for name, old, new, must in [      # the evaluator's wrong files B, C and D (A is a rehearsal file)
        ("B: empties the history of a promise cancelled earlier", KEEP,
         '"history": [dict(e) for e in p["history"]] if p["status"] == "open" or p["id"] == promise_id else []', ["T13", "T15"]),
        ("C: keeps only the oldest event", KEEP, '"history": [dict(e) for e in p["history"][:1]]', ["T13", "T14", "T15"]),
        ("D: deletes a cancelled promise that is not first", '    for p in book["promises"]:\n        item = {',
         '    for i, p in enumerate(book["promises"]):\n        if i > 0 and p["id"] == promise_id:\n            continue\n        item = {',
         ["T13", "T14", "T15"])]:
    assert GOOD.count(old) == 1
    report, data = vr.validate(reply(content=GOOD.replace(old, new)), "n1", ALLOWED, LIMITS)
    d = fresh("evaluator")
    (d / "candidate.py").write_bytes(data)
    verdict = tests_json(d)
    check("the tests refuse wrong file " + name, verdict["failed"] == must and verdict["complete"], verdict)

d = fresh("calibration")
(d / "validate.json").write_text(json.dumps({"status": "CANDIDATE", "rules_failed": []}), encoding="utf-8")
(d / "tests.json").write_text(json.dumps({"fault": "", "failed": []}), encoding="utf-8")
rc, _, text = run("controller.py", "calibration-verdict", "--control", CONTROL, "--source", "fixture-wrong", "--dir", d)
check("calibration stops if the wrong file is NOT refused (a checker that passes everything)", rc != 0, text)
(d / "tests.json").write_text(json.dumps({"fault": "", "failed": ["T01"]}), encoding="utf-8")
rc, _, text = run("controller.py", "calibration-verdict", "--control", CONTROL, "--source", "fixture-correct", "--dir", d)
check("calibration stops if the correct file is refused (a checker that refuses everything)", rc != 0, text)
for said, want in (("PROBE FAILED: /run is not empty\n", "SANDBOX_NOT_EMPTY_run"),
                   ("PROBE FAILED: the network is reachable; /dev/shm is not empty\n", "SANDBOX_NETWORK,SANDBOX_NOT_EMPTY_dev-shm"),
                   ("unshare: something else went wrong\n", "SANDBOX_NOT_PROVED"), ("", "SANDBOX_NOT_PROVED")):
    d = fresh("probe")
    (d / "probe.out").write_text(said, encoding="utf-8")
    rc, outs, _ = run("controller.py", "calibration-reason", "--control", CONTROL, "--source", "", "--dir", d)
    check("a failed sandbox gives its reason: " + want, rc == 2 and outs.get("stop_reason") == want, outs)
rc, outs, _ = run("controller.py", "calibration-reason", "--control", CONTROL, "--source", "fixture-wrong", "--dir", d)
check("a wrong calibration result names the file", outs.get("stop_reason") == "CALIBRATION_WRONG_fixture-wrong", outs)
d = fresh("verdict")
(d / "candidate.py").write_text("x\n", encoding="ascii")
(d / "sandbox.out").write_text("m T01 PASS\nother T02 PASS\nm DONE 15\n", encoding="utf-8")
rc, _, text = run("controller.py", "tests-verdict", "--marker", "m", "--out", d / "sandbox.out", "--exit-code", "0",
                  "--candidate", d / "candidate.py", "--expectations", CONTROL / "job" / "expectations.json")
check("result lines without the run's marker do not count, and a short result is not a pass",
      json.loads(text)["passed"] is False and json.loads(text)["complete"] is False, text)
(d / "sandbox.out").write_text("".join("m T%02d PASS\n" % i for i in range(1, 16)) + "m DONE 15\n", encoding="utf-8")
rc, _, text = run("controller.py", "tests-verdict", "--marker", "m", "--out", d / "sandbox.out", "--exit-code", "124",
                  "--candidate", d / "candidate.py", "--expectations", CONTROL / "job" / "expectations.json")
check("fifteen passes with a timeout exit code is still not a pass", json.loads(text)["passed"] is False, text)

# ------------------------------------------------------------------ 3. stage A: no checker set up
L = fresh("ledger")
a = Attempt(L, "A-01", 1, "fixture-wrong", 1001)
check("A-01 attempt 1 is admitted", a.admit() == 0 and len(a.nonce) == 32)
a.build(); a.check()
check("the wrong file fails the fixed tests", a.status == "CANDIDATE_FAILED", a.status)
a.close(review="skipped", keep="skipped")
check("wrong file: outcome REFUSED_TESTS, counted, retryable",
      a.outcome == "REFUSED_TESTS" and a.record().get("retryable") is True, a.outcome)
check("wrong file: the notice names the clauses not met and allows one more attempt",
      a.record().get("diagnosis_ids") == ["C1", "C3", "C4", "C5", "C6", "C7", "C8", "C9"] and "Not met:" in a.body
      and "One more attempt is allowed." in a.body, a.body)
check("wrong file: nothing was accepted", not (L / "accepted").exists())
b = Attempt(L, "A-01", 2, "fixture-correct", 1002)
b.admit(); b.build(); b.check()
check("the correct file passes all fifteen fixed tests", b.status == "CANDIDATE_PASSED", b.status)
check("attempt 2 is told which clauses failed and in what way, and no test is named",
      sorted(json.loads(b.feedback)) == ["how", "ids", "previous_outcome"] and json.loads(b.feedback)["ids"] == ["C1", "C3", "C4", "C5", "C6", "C7", "C8", "C9"]
      and "T0" not in b.feedback and "T1" not in b.feedback, b.feedback)
b.close(review="failure", keep="skipped")
check("no checker set up: outcome REVIEW_ERROR and nothing accepted",
      b.outcome == "REVIEW_ERROR" and not (L / "accepted").exists(), b.outcome)
check("the notice says the attempt limit is reached", "The attempt limit is reached." in b.body, b.body)
c = Attempt(L, "A-01", 3, "fixture-correct", 1003)
check("a third attempt is refused (limit of two)", c.admit() == 2 and c.refusal == "ATTEMPT_LIMIT", c.refusal)
c.close(admit="failure", build="skipped", check="skipped", review="skipped", keep="skipped", O_ADMIT_REFUSAL=c.refusal)
check("the refused run is recorded as NOT_STARTED and is not counted",
      c.outcome == "NOT_STARTED" and (L / "refusals" / "1003.json").exists()
      and not (L / "attempts" / "A-01" / "3").exists() and "attempt limit" in c.body, c.body)
c2 = Attempt(L, "A-01", 2, "fixture-correct", 1004)
check("repeating a used attempt number is refused", c2.admit() == 2 and c2.refusal == "ATTEMPT_NOT_NEXT", c2.refusal)
c3 = Attempt(L, "A-01", 1, "fixture-sneaky", 1005)
check("a source not allowed for this work is refused", c3.admit() == 2 and c3.refusal == "SOURCE_NOT_ALLOWED", c3.refusal)
c4 = Attempt(L, "Z-99", 1, "fixture-correct", 1006)
check("work that is not on the fixed list is refused", c4.admit() == 2 and c4.refusal == "UNKNOWN_WORK", c4.refusal)

# ------------------------------------------------------------------ 4. stage B: tests and checker both needed
L = fresh("ledger")
a = Attempt(L, "B-01", 1, "fixture-wrong", 2001)
a.admit(); a.build(); a.check(); a.close(review="skipped", keep="skipped")
check("B-01 attempt 1 (wrong file) is refused by the tests", a.outcome == "REFUSED_TESTS", a.outcome)
b = Attempt(L, "B-01", 2, "fixture-correct", 2002)
b.admit(); b.build(); b.check(); b.review()
check("checker agrees and passes the correct file", b.verdict == "PASS", b.verdict)
request1 = (b.review_dir / "request1.json").read_text(encoding="utf-8")
request2 = json.loads((b.review_dir / "request2.json").read_text(encoding="utf-8"))
check("call 1 is not shown the expected result, the tests or the file",
      "expected_after" not in request1 and "def t01" not in request1 and "def cancel_promise" not in request1)
check("neither call offers the checker any tool", "tools" not in json.loads(request1) and "tools" not in request2)
check("call 2 contains the exact file that was tested",
      base64.b64decode(b.env["O_CANDIDATE_B64"]).decode("ascii").rstrip("\n") in request2["messages"][0]["content"])
rc, text = b.keep()
check("the correct file is kept", rc == 0 and (L / "accepted" / "B-01" / "promises.py").read_bytes()
      == base64.b64decode(b.env["O_CANDIDATE_B64"]), text)
b.close()
check("close reports KEPT and cannot change it", b.outcome == "KEPT" and "ACCEPTED" in b.body
      and "declared this as untested" in b.body, b.body)
rc, text = b.keep()
check("a second keep of the same work is refused", rc == 2 and "NOT_CLOSED" in text and "NOT_ACCEPTED_BEFORE" in text, text)
c = Attempt(L, "B-01", 3, "fixture-correct", 2003)
check("a replay after acceptance is refused", c.admit() == 2 and c.refusal == "ALREADY_ACCEPTED", c.refusal)
rc, _, text = run("controller.py", "guard", "--expect-event", "workflow_dispatch", env={"G_RUN_ATTEMPT": "2"})
check("a GitHub re-run is refused by the guard", rc == 2 and "RERUN_REFUSED" in text, text)
rc, outs, text = run("controller.py", "close", "--ledger", L, "--control", CONTROL, "--work", "B-01", "--attempt", "2",
                     "--source", "fixture-correct", "--run-id", "2002", env={"G_RUN_ATTEMPT": "2"})
check("a re-run records nothing", outs.get("outcome") == "RERUN_REFUSED", text)

s = Attempt(L, "B-02", 1, "fixture-sneaky", 2004)
s.admit(); s.build(); s.check()
check("the sneaky file passes all fifteen fixed tests (the tests alone cannot see it)", s.status == "CANDIDATE_PASSED")
s.review(call2={"verdict": "FAIL", "failed_clauses": ["C9"], "disputed_tests": [],
                "notes": "The file drops promise P-999 <b>see</b> http://example.invalid"})
rc, text = s.keep()
check("a file the checker failed cannot be kept", rc == 2 and "REVIEWED" in text and "STATUS" in text, text)
s.close(keep="skipped")
check("sneaky file: outcome REFUSED_REVIEW naming clause C9",
      s.outcome == "REFUSED_REVIEW" and s.record().get("diagnosis_ids") == ["C9"] and "C9:" in s.body, s.body)
check("the checker's free text reaches the owner only as plain characters",
      "<" not in s.body and "http://" not in s.body and "not verified" in s.body, s.body)
s2 = Attempt(L, "B-02", 2, "fixture-correct", 2005)
s2.admit(); s2.build(); s2.check(); s2.review(); rc, text = s2.keep(); s2.close()
check("B-02 attempt 2 (correct file) is kept", rc == 0 and s2.outcome == "KEPT", text)

x = Attempt(L, "B-03", 1, "fixture-correct", 2006)
x.admit(); x.build()
x.close(check="cancelled", review="skipped", keep="skipped")
check("a run cancelled mid-way is counted as INCOMPLETE with nothing accepted",
      x.outcome == "INCOMPLETE" and not (L / "accepted" / "B-03").exists(), x.outcome)
y = Attempt(L, "B-03", 2, "fixture-correct", 2007)
y.admit()
rc, _, text = run("controller.py", "open-attempts", "--ledger", L)
check("an attempt that was started and never closed is found", text.strip() == "B-03 2 2007", text)
run("controller.py", "vanish", "--ledger", L, "--control", CONTROL, "--work", "B-03", "--attempt", "2", "--run-status", "in_progress")
check("a run that is still going is left alone", not y.record())
run("controller.py", "vanish", "--ledger", L, "--control", CONTROL, "--work", "B-03", "--attempt", "2", "--run-status", "completed")
check("a run that ended without a result is closed as VANISHED", y.record().get("outcome") == "VANISHED")
rc, _, text = run("controller.py", "notices", "--ledger", L, "--max-age-hours", "48")
check("every closed run has exactly one notice on record",
      sorted(line.split("\t")[0] for line in text.strip().splitlines()) == ["2001", "2002", "2004", "2005", "2006", "2007"]
      and all(len(line.split("\t")) == 3 for line in text.strip().splitlines()), text)
rc, _, text = run("controller.py", "recorded-runs", "--ledger", L)
check("every run that left a record is listed", text.split() == ["2001", "2002", "2004", "2005", "2006", "2007", "9"], text)
z = Attempt(L, "B-03", 3, "fixture-correct", 2008)
check("no third attempt after two counted ones", z.admit() == 2 and z.refusal == "ATTEMPT_LIMIT", z.refusal)

# ------------------------------------------------------------------ 5. disputes
L = fresh("ledger")
d1 = Attempt(L, "B-01", 1, "fixture-correct", 3001)
d1.admit(); d1.build(); d1.check()
d1.review(answers=dict(EXPECTED_ANSWERS, Q09="RAISE_VALUEERROR"))
check("a different reading of the objective is a TEST_DISPUTE, not a pass or a fail", d1.verdict == "TEST_DISPUTE")
rc, text = d1.keep()
check("a disputed file cannot be kept", rc == 2, text)
d1.close(keep="skipped")
evidence = json.loads((L / "attempts" / "B-01" / "1" / "evidence" / "review.json").read_text(encoding="utf-8"))
check("dispute: both readings are saved and the tests in question are named",
      d1.outcome == "TEST_DISPUTE" and evidence["call1"]["answers"]["Q09"] == "RAISE_VALUEERROR"
      and evidence["call1"]["expected"]["Q09"] == "RAISE_KEYERROR" and d1.record()["diagnosis_ids"] == ["T09"]
      and "The tests expect RAISE_KEYERROR. The checker reads RAISE_VALUEERROR." in d1.body, d1.body)
check("a test dispute goes to the evaluator, not to James", "WHO DECIDES: the AI Chief of Staff evaluator" in d1.body
      and "WHO DECIDES: you" not in d1.body, d1.body)
d2 = Attempt(L, "B-01", 2, "fixture-correct", 3002)
check("a dispute cannot be retried under the same work number", d2.admit() == 2 and d2.refusal == "NOT_RETRYABLE", d2.refusal)
d3 = Attempt(L, "B-02", 1, "fixture-correct", 3003)
d3.admit(); d3.build(); d3.check()
d3.review(call2={"verdict": "TEST_DISPUTE", "failed_clauses": [], "disputed_tests": ["T10"], "notes": "T10 asks too much."})
d3.close(keep="skipped")
check("the checker can dispute a test after reading the file", d3.outcome == "TEST_DISPUTE"
      and d3.record()["diagnosis_ids"] == ["T10"], d3.outcome)

d4 = Attempt(L, "B-03", 1, "fixture-correct", 3004)
d4.admit(); d4.build(); d4.check()
d4.review(answers=dict(EXPECTED_ANSWERS, Q09="RAISE_VALUEERROR", Q11="OBJECTIVE_DOES_NOT_SAY")); d4.close(keep="skipped")
check("only a question the objective leaves open goes to James, and it blocks the work",
      d4.outcome == "OBJECTIVE_UNCLEAR" and d4.record()["diagnosis_ids"] == ["T11"] and d4.record()["retryable"] is False
      and "WHO DECIDES: you" in d4.body and "for the evaluator, not for you" in d4.body, d4.body)

# ------------------------------------------------------------------ 6. keep refuses anything that does not match exactly
L = fresh("ledger")
k = Attempt(L, "B-01", 1, "fixture-correct", 4001)
k.admit(); k.build(); k.check(); k.review()
sneaky = (CONTROL / "job" / "fixtures" / "sneaky_special_case.py").read_bytes()
check_ev = unb64(k.env["O_CHECK_EVIDENCE_B64"])
review_ev = unb64(k.env["O_REVIEW_EVIDENCE_B64"])


def changed(evidence, path, value):
    copy = json.loads(json.dumps(evidence))
    node = copy
    for key in path[:-1]:
        node = node[key]
    if value is None:
        node.pop(path[-1])
    else:
        node[path[-1]] = value
    return b64(json.dumps(copy).encode("utf-8"))


tampers = [
    ("the file changed after the checks", "FILE_HASH", {"O_CANDIDATE_B64": b64(sneaky)}),
    ("a different file with its own matching hash", "VALIDATED",
     {"O_CANDIDATE_B64": b64(sneaky), "O_CANDIDATE_SHA256": hashlib.sha256(sneaky).hexdigest()}),
    ("a reference from another run", "NONCE", {"O_NONCE": "0" * 32}),
    ("a review of a different file", "REVIEWED",
     {"O_REVIEW_EVIDENCE_B64": changed(review_ev, ["call2", "candidate_sha256"], "0" * 64)}),
    ("a review from another run", "REVIEWED",
     {"O_REVIEW_EVIDENCE_B64": changed(review_ev, ["call2", "nonce"], "0" * 32)}),
    ("a review made against other fixed files", "REVIEWED",
     {"O_REVIEW_EVIDENCE_B64": changed(review_ev, ["call2", "manifest_sha256"], "0" * 64)}),
    ("a FAIL verdict relabelled PASS", "REVIEWED",
     {"O_REVIEW_EVIDENCE_B64": changed(review_ev, ["call2", "verdict"], "FAIL")}),
    ("the second call missing", "REVIEWED", {"O_REVIEW_EVIDENCE_B64": changed(review_ev, ["call2"], None)}),
    ("a review by a different model", "REVIEWED",
     {"O_REVIEW_EVIDENCE_B64": changed(review_ev, ["call2", "model"], "some-other-model")}),
    ("a missing test result", "TESTED", {"O_CHECK_EVIDENCE_B64": changed(check_ev, ["tests", "results", "T12"], None)}),
    ("a failed test marked as passed overall", "TESTED",
     {"O_CHECK_EVIDENCE_B64": changed(check_ev, ["tests", "results", "T04"], "FAIL:AssertionError")}),
    ("an incomplete test run", "TESTED", {"O_CHECK_EVIDENCE_B64": changed(check_ev, ["tests", "complete"], False)}),
    ("no explicit PASS verdict", "STATUS", {"O_VERDICT": ""}),
    ("no explicit test status", "STATUS", {"O_CHECK_STATUS": ""}),
    ("unreadable evidence", "UNREADABLE", {"O_CANDIDATE_B64": "***"}),
]
for name, fact, change in tampers:
    copy = fresh("ledger-copy")
    shutil.copytree(L, copy, dirs_exist_ok=True)
    rc, text = k.keep(ledger=copy, **change)
    check("keep refuses: %s (%s)" % (name, fact), rc == 2 and fact in text and not (copy / "accepted").exists(), text)
for name, fact, kwargs in [("a different controller version", "VERSION", {"sha": "b" * 40}),
                           ("different fixed files", "VERSION", {"manifest": "0" * 64}),
                           ("a different run", "RUN", {"run_id": "9999"})]:
    copy = fresh("ledger-copy")
    shutil.copytree(L, copy, dirs_exist_ok=True)
    rc, text = k.keep(ledger=copy, **kwargs)
    check("keep refuses: %s (%s)" % (name, fact), rc == 2 and fact in text and not (copy / "accepted").exists(), text)
rc, text = k.keep()
check("with nothing changed, the same attempt IS kept (so the refusals above were real)", rc == 0, text)

# ------------------------------------------------------------------ 7. a real builder's reply, the stop form, and halts
L = fresh("ledger")
w = Attempt(L, "W-0001", 1, "codex", 5001)
check("W-0001 is admitted only from the real builder", w.admit() == 0)
rc, _, prompt = run("controller.py", "codex-prompt", "--control", CONTROL, "--work", "W-0001", "--attempt", "1",
                    "--nonce", w.nonce, "--feedback", w.feedback)
check("the assignment is complete: no unfilled placeholder, this run's reference, the objective, no tests",
      rc == 0 and "{{" not in prompt and w.nonce in prompt and "C9  No promise's history" in prompt
      and "def t01" not in prompt and "P-999" not in prompt and "This is the first attempt." in prompt, prompt[:200])
w.build(raw=json.dumps({"nonce": w.nonce, "path": "promises.py", "content": with_body("import os"),
                        "untested": "Not run."}).encode("utf-8"))
w.check(); w.close(review="skipped", keep="skipped")
check("a reply that breaks the file rules is refused without being run",
      w.outcome == "REFUSED_VALIDATION" and w.record()["diagnosis_ids"] == ["V08"]
      and not (w.dir / "check" / "candidate.py").exists() and not (L / "state").exists(), w.body)
w2 = Attempt(L, "W-0001", 2, "codex", 5002)
w2.admit()
rc, _, prompt2 = run("controller.py", "codex-prompt", "--control", CONTROL, "--work", "W-0001", "--attempt", "2",
                     "--nonce", w2.nonce, "--feedback", w2.feedback)
check("attempt 2 is told the rule that was broken, in plain words",
      "because it broke these file rules:\n- V08: the file used syntax or a constant that is not permitted\nWrite the whole file again" in prompt2, prompt2[-300:])
w2.build(raw=json.dumps({"nonce": w2.nonce, "kind": "OBJECTIVE_UNCLEAR", "stop": "C7 contradicts C2 <script>alert(1)</script>"}).encode("utf-8"))
w2.check(); w2.close(review="skipped", keep="skipped")
check("the builder's stop goes to the owner as BUILDER_STOPPED, in plain characters, and is not retryable",
      w2.outcome == "BUILDER_STOPPED" and "<" not in w2.body and "not verified" in w2.body
      and "WHO DECIDES: you" in w2.body and w2.record()["retryable"] is False and not (L / "state").exists(), w2.body)
L2 = fresh("ledger")
w3 = Attempt(L2, "W-0001", 1, "codex", 5003)
w3.admit()
w3.build(raw=json.dumps({"nonce": w3.nonce, "kind": "CANNOT_MEET_FILE_RULES", "stop": "C2 needs copy.deepcopy"}).encode("utf-8"))
w3.check(); w3.close(review="skipped", keep="skipped")
check("a stop about the file rules goes to the evaluator, not to James", w3.outcome == "BUILDER_BLOCKED"
      and "WHO DECIDES: the AI" in w3.body and w3.record()["retryable"] is False, w3.body)
w4 = Attempt(fresh("ledger"), "W-0001", 1, "codex", 5004)
w4.admit()
w4.build(raw=json.dumps({"nonce": w4.nonce, "path": "promises.py", "content": GOOD + "# \ud800\n", "untested": "x"}).encode("utf-8"))
w4.check(); w4.close(review="skipped", keep="skipped")
check("a broken character in the builder's file is an ordinary refusal (V05), not a controller fault",
      w4.outcome == "REFUSED_VALIDATION" and w4.record()["diagnosis_ids"] == ["V05"]
      and "One more attempt is allowed." in w4.body, w4.body)

MOST = ai_io.most(LIMITS, "builder")
BUILDER_CALL = ai_io.exact(LIMITS, "builder", {"input": 2000, "cached": 0, "cache_write": 0, "output": 1500})
for name, env, want, cost in [
        ("a reason and a known cost", {"O_BUILD_REASON": "OPENAI_EMPTY_REPLY", "O_BUILD_CALLS_B64": b64(json.dumps([BUILDER_CALL]).encode())},
         "the reply was empty", "OpenAI: $0.0760 for 1 call"),
        ("a refusal that cost nothing", {"O_BUILD_REASON": "OPENAI_MONTHLY_LIMIT", "O_BUILD_CALLS_B64": b64(json.dumps([ai_io.free(LIMITS, "builder")]).encode())},
         "OpenAI: a monthly spending limit has been reached", "OpenAI: $0.0000 for 1 call"),
        ("a job that reported nothing at all", {}, "not reported", "OpenAI: known $0.0000, at most $5.4000 for 1 call")]:
    L2 = fresh("ledger")
    h = Attempt(L2, "W-0001", 1, "codex", 5100)
    h.admit()
    h.close(build="failure", check="skipped", review="skipped", keep="skipped", **env)
    check("builder failed, %s: the notice gives both" % name, h.outcome == "BUILD_ERROR" and want in h.body and cost in h.body
          and "Known to be spent since" in h.body and "The most it could be since" in h.body and not (L2 / "state").exists(), h.body)
L2 = fresh("ledger")
h = Attempt(L2, "W-0001", 1, "codex", 5200)
h.admit()
run("controller.py", "vanish", "--ledger", L2, "--control", CONTROL, "--work", "W-0001", "--attempt", "1", "--run-status", "completed")
check("a run that vanished is counted at the most it could have cost, at both companies",
      "The most it could be since this project was set up: $6.5400 (OpenAI $5.4000, Anthropic $1.1400)" in h.record().get("notice_body", "")
      and "Known to be spent since this project was set up: $0.0000" in h.record()["notice_body"] and "Counted at the most: this run." in h.record()["notice_body"], h.record().get("notice_body"))
check("a second attempt still fits under the trial's own limit", Attempt(L2, "W-0001", 2, "codex", 5201).admit() == 0)
for spent, want in ((19.60, 0), (19.6001, 2)):
    L2 = fresh("ledger")
    (L2 / "keychecks" / "8.json").write_text(json.dumps({"run_id": "8", "ok": False, "controller_sha": SHA, "at": "2026-12-29T00:00:00Z",
                                                          "calls": [dict(MOST, micro_usd=round(spent * 1000000))]}))
    h = Attempt(L2, "W-0001", 1, "codex", 5300)
    rc = h.admit()
    check("OpenAI total $%.4f plus one more maximum of $5.40: %s" % (spent, "admitted" if want == 0 else "refused, over $25"),
          rc == want and h.refusal == ("" if want == 0 else "OPENAI_TOTAL_TOO_HIGH"), h.refusal)
for name, body in (("no key check on record", None), ("the newest key check failed", {"ok": False, "controller_sha": SHA}),
                   ("the key check was made at another version", {"ok": True, "controller_sha": "b" * 40})):
    L2 = fresh("ledger")
    if body is None:
        (L2 / "keychecks" / "9.json").unlink()
    else:
        (L2 / "keychecks" / "10.json").write_text(json.dumps(dict(body, run_id="10", calls=[], at="2026-12-30T01:00:00Z")))
    for work, source in (("B-03", "fixture-correct"), ("W-0001", "codex")):
        h = Attempt(L2, work, 1, source, 5400)
        check("%s: %s is refused before it is counted" % (name, work), h.admit() == 2 and h.refusal == "KEY_CHECK_NEEDED"
              and not (L2 / "attempts").exists(), h.refusal)
    check("%s: stage A does not need one" % name, Attempt(L2, "A-01", 1, "fixture-wrong", 5401).admit() == 0)

L = fresh("ledger")
i = Attempt(L, "A-01", 1, "fixture-correct", 6001)
i.close(preflight="failure", admit="skipped", build="skipped", check="skipped", review="skipped", keep="skipped",
        O_STOP_REASON="NON_OWNER_DISPATCH", G_ACTOR="someone-else")
check("a run started by anyone but the owner is not started, and halts everything",
      i.outcome == "NOT_STARTED" and json.loads((L / "state" / "halt.json").read_text())["reason"] == "NON_OWNER_DISPATCH"
      and "someone other than the owner" in i.body, i.body)
L = fresh("ledger")
i = Attempt(L, "A-01", 1, "fixture-wrong", 6003)
i.close(preflight="failure", admit="skipped", build="skipped", check="skipped", review="skipped", keep="skipped",
        O_STOP_REASON="SANDBOX_NOT_EMPTY_run")
check("the notice says in plain words which sandbox property failed",
      i.outcome == "NOT_STARTED" and "must look empty" in i.body and "not reported" not in i.body, i.body)
L = fresh("ledger")
j = Attempt(L, "A-01", 1, "fixture-correct", 6002)
j.close(admit="success", build="skipped", check="skipped", review="skipped", keep="skipped")
check("an admit that left no record halts everything (the record does not add up)",
      j.outcome == "NOT_STARTED" and json.loads((L / "state" / "halt.json").read_text())["reason"] == "LEDGER_INCONSISTENT")

# ------------------------------------------------------------------ 8. guard, controls, inputs, install
def guard(**env):
    rc, outs, text = run("controller.py", "guard", "--expect-event", env.pop("expect", "workflow_dispatch"), env=env)
    return rc, outs.get("stop_reason", "")


check("guard passes an owner-started first run of the approved version on main", guard() == (0, ""))
check("guard stops when the approved version is not set", guard(G_APPROVED_SHA="") == (2, "PIN_MISSING"))
check("guard stops on any other version", guard(G_SHA="c" * 40) == (2, "PIN_MISMATCH"))
check("guard stops off the main branch", guard(G_REF="refs/heads/other") == (2, "NOT_MAIN"))
check("guard stops on another kind of trigger", guard(G_EVENT="push") == (2, "WRONG_EVENT"))
check("guard stops a run someone else triggered", guard(G_TRIGGERING_ACTOR="someone-else") == (2, "NON_OWNER_DISPATCH"))
ROBOT = {"G_ACTOR": "github-actions[bot]", "G_TRIGGERING_ACTOR": "github-actions[bot]"}
check("guard lets the fixed rehearsal software start a run marked as rehearsable", guard(G_REHEARSABLE="yes", **ROBOT) == (0, ""))
check("guard stops the same robot anywhere else (the real builder, the key check)",
      guard(G_REHEARSABLE="no", **ROBOT) == (2, "NON_OWNER_DISPATCH") and guard(**ROBOT) == (2, "NON_OWNER_DISPATCH"))
check("guard stops a person who is not the owner even where rehearsal is allowed",
      guard(G_REHEARSABLE="yes", G_ACTOR="someone-else") == (2, "NON_OWNER_DISPATCH"))
check("the hourly sweep is allowed on its schedule", guard(expect="schedule,workflow_dispatch", G_EVENT="schedule",
                                                           G_ACTOR="github-actions[bot]") == (0, ""))


def controls(private=True, drop=None):
    d = fresh("controls")
    rules = {"main": ["update", "deletion", "non_fast_forward"], "ledger": ["deletion", "non_fast_forward"],
             "new": ["creation", "deletion", "non_fast_forward"]}
    (d / "repo.json").write_text(json.dumps({"private": private}), encoding="utf-8")
    for branch, types in rules.items():
        kept = [{"type": t} for t in types if (branch, t) != drop]
        (d / ("rules-%s.json" % branch)).write_text(json.dumps(kept), encoding="utf-8")
    rc, outs, _ = run("controller.py", "controls", "--dir", d)
    return rc, outs.get("stop_reason", "")


check("controls pass when every lock is present", controls() == (0, ""))
check("controls stop if the project is public", controls(private=False) == (2, "PROJECT_NOT_PRIVATE"))
check("controls stop if main can be updated", controls(drop=("main", "update")) == (2, "BRANCH_RULES_MISSING_MAIN_update"))
check("controls stop if the record could be rewritten",
      controls(drop=("ledger", "non_fast_forward")) == (2, "BRANCH_RULES_MISSING_LEDGER_non_fast_forward"))
check("controls stop if new branches can be created", controls(drop=("new", "creation")) == (2, "BRANCH_RULES_MISSING_NEW_creation"))


def inputs(work, source, **env):
    rc, outs, _ = run("controller.py", "inputs", "--limits", CONTROL / "limits.json", "--work", work, "--source", source, env=env)
    return rc, outs.get("stop_reason", "")


check("a source allowed for the work passes", inputs("A-01", "fixture-wrong") == (0, "") and inputs("W-0001", "codex") == (0, ""))
check("ready-made files cannot be used for the real work", inputs("W-0001", "fixture-correct") == (2, "SOURCE_NOT_ALLOWED"))
check("the real builder cannot be used for rehearsal work", inputs("A-01", "codex")[1] == "SOURCE_NOT_ALLOWED")

d = fresh("install")
limits = json.loads((CONTROL / "limits.json").read_text(encoding="utf-8"))
branches = {name: ("%x" % (index + 1)) * 40 for index, name in enumerate(sorted(limits["branches"]))}
(d / "limits.json").write_text(json.dumps(dict(limits, branches=branches)), encoding="utf-8")


def install(heads, root=None, merge="", changes=()):
    story = ["head " + heads["ledger"], "root " + (root or branches["ledger"])] + (["merge " + merge] if merge else [])
    (d / "story.txt").write_text("\n".join(story + ["change " + c for c in changes]) + "\n", encoding="utf-8")
    (d / "heads.txt").write_text("".join("%s\trefs/heads/%s\n" % (sha, name) for name, sha in heads.items()), encoding="utf-8")
    rc, outs, _ = run("controller.py", "install-check", "--limits", d / "limits.json", "--heads", d / "heads.txt", "--story", d / "story.txt")
    return rc, outs.get("stop_reason", "")


check("install check passes when every branch is as reviewed", install(dict(branches, main=SHA)) == (0, ""))
check("install check stops if the record began differently",
      install(dict(branches, main=SHA, ledger="f" * 40), root="f" * 40) == (2, "BRANCH_NOT_AS_REVIEWED_LEDGER"))
later = dict(branches, main=SHA, ledger="f" * 40)
check("install check passes after two key checks", install(later, changes=["A\tkeychecks/12.json", "A\tkeychecks/13.json"]) == (0, ""))
check("install check stops if two histories were joined",
      install(later, merge="e" * 40, changes=["A\tkeychecks/12.json"]) == (2, "BRANCH_NOT_AS_REVIEWED_LEDGER"))
for change in ("A\tattempts/A-01/1/started.json", "M\tkeychecks/12.json", "D\tkeychecks/12.json", "M\tREADME.md", "A\tstate/halt.json",
               "A\tkeychecks/12.json.txt", "A\tkeychecks/../x.json"):
    check("install check stops if the record already has %s" % change.replace("\t", " "), install(later, changes=[change]) == (2, "RECORD_ALREADY_USED"))
check("install check stops if an extra branch exists",
      install(dict(branches, main=SHA, extra="f" * 40)) == (2, "UNEXPECTED_BRANCH_extra"))
# ------------------------------------------------------------------ 9. replies from the checker's service: fail closed
d = fresh("replies")
run("review.py", "request1", "--control", CONTROL, "--out", d / "request1.json")


DUMMY = "dummy-anthropic-key-0000--test"


def call1(status, body, curl_exit="0"):
    """Returns the reason ("" = a usable reply) and the recorded call."""
    CALLS.unlink(missing_ok=True)
    REASON.unlink(missing_ok=True)
    (d / "response.json").write_text(body, encoding="utf-8")
    rc, _, text = run("review.py", "check1", "--control", CONTROL, "--request", d / "request1.json",
                      "--response", d / "response.json", *answered(status, curl_exit), "--out", d / "call1.json", env={"AI_KEY": DUMMY})
    why = REASON.read_text() if REASON.exists() else ""
    assert (rc == 0) == (why == ""), text
    return why.replace("ANTHROPIC_", ""), json.loads(CALLS.read_text())


def error(kind, message, **details):
    return json.dumps({"type": "error", "error": dict({"type": kind, "message": message}, **({"details": details} if details else {}))})


why, call = call1("200", model_reply(EXPECTED_ANSWERS))
check("a good reply is recorded with its real cost", why == "" and len(call) == 1 and call[0]["known"] and call[0]["micro_usd"] == 6000, call)
for name, status, curl_exit, body, want, known in [
        ("wrong key", "401", "0", error("authentication_error", "invalid x-api-key"), "BAD_KEY", True),
        ("no credit", "400", "0", error("invalid_request_error", "Your credit balance is too low to access the Anthropic API."), "NO_CREDIT", True),
        ("no credit (402)", "402", "0", error("billing_error", "x"), "NO_CREDIT", True),
        ("monthly limit", "400", "0", error("invalid_request_error", "You have reached your specified API usage limits."), "MONTHLY_LIMIT", True),
        ("monthly limit of the workspace", "400", "0", error("invalid_request_error", "You have reached your specified workspace API usage limits."), "MONTHLY_LIMIT", True),
        ("enforced spend limit", "429", "0", error("rate_limit_error", "x", error_code="enforced_spend_limit_reached"), "MONTHLY_LIMIT", True),
        ("rate limit", "429", "0", error("rate_limit_error", "x"), "RATE_LIMIT", True),
        ("model not available", "404", "0", error("not_found_error", "model: x"), "MODEL_NOT_AVAILABLE", True),
        ("data retention", "400", "0", error("invalid_request_error", "In order to access this model, your organization must have data retention enabled"), "DATA_RETENTION", True),
        ("service busy (529)", "529", "0", error("overloaded_error", "x"), "SERVICE_BUSY", False),
        ("service error (500)", "500", "0", "{}", "SERVICE_FAULT", False), ("bad request", "400", "0", "{}", "REQUEST_REFUSED", True),
        ("never connected", "000", "7", "", "NOT_REACHED", True), ("no answer in time", "000", "28", "", "TIMEOUT", False),
        ("cut off by the time limit", "200", "28", "{", "REPLY_CUT_OFF", False), ("connection dropped", "200", "18", "{", "DROPPED_CONNECTION", False),
        ("too big", "200", "63", "{", "OVERSIZED_REPLY", False), ("nothing in it", "200", "0", "", "EMPTY_REPLY", False),
        ("unreadable", "200", "0", "not json", "NONSENSE_REPLY", False),
        ("did not fit the required form", "200", "0", model_reply({}, stop_reason="schema_enforcement_failed"), "NONSENSE_REPLY", True),
        ("a different model answered", "200", "0", model_reply(EXPECTED_ANSWERS, model="another-model"), "WRONG_MODEL", True),
        ("the model declined", "200", "0", model_reply(EXPECTED_ANSWERS, stop_reason="refusal"), "AI_DECLINED", True),
        ("it reached the length limit", "200", "0", model_reply(EXPECTED_ANSWERS, stop_reason="max_tokens"), "REPLY_TOO_LONG", True),
        ("the text is not JSON", "200", "0", model_reply(None, text="PASS"), "NONSENSE_REPLY", True),
        ("the key is in it", "200", "0", model_reply(dict(EXPECTED_ANSWERS, Q01=DUMMY)), "KEY_IN_REPLY", False),
        ("a question left out", "200", "0", model_reply({k: v for k, v in EXPECTED_ANSWERS.items() if k != "Q12"}), "NONSENSE_REPLY", True),
        ("an answer outside the list", "200", "0", model_reply(dict(EXPECTED_ANSWERS, Q01="MAYBE")), "NONSENSE_REPLY", True)]:
    why, call = call1(status, body, curl_exit)
    check("checker reply, %s: stop, %s, cost %s" % (name, want, "known" if known else "at most"),
          why == want and call[0]["known"] is known and ai_io.say("ANTHROPIC_" + want), (why, call))

k2 = fresh("replies")
shutil.copytree(k.review_dir, k2, dirs_exist_ok=True)
for name, obj in [("PASS with a failed clause listed", dict(PASS2, failed_clauses=["C1"])),
                  ("FAIL with no clause named", dict(PASS2, verdict="FAIL")),
                  ("a clause that does not exist", {"verdict": "FAIL", "failed_clauses": ["C99"], "disputed_tests": [], "notes": ""}),
                  ("a verdict outside the three allowed", dict(PASS2, verdict="APPROVED")),
                  ("an extra field", dict(PASS2, approved=True))]:
    (k2 / "response2.json").write_text(model_reply(obj), encoding="utf-8")
    rc, _, text = run("review.py", "check2", "--control", CONTROL, "--request", k2 / "request2.json",
                      "--response", k2 / "response2.json", *answered(), "--candidate", k2 / "candidate.py",
                      "--nonce", "0" * 32, "--manifest", MANIFEST, "--out", k2 / "call2x.json")
    check("checker verdict, %s: stop" % name, rc == 2 and not (k2 / "call2x.json").exists(), text)
(k2 / "candidate.py").write_bytes(sneaky)
rc, _, text = run("review.py", "request2", "--control", CONTROL, "--candidate", k2 / "candidate.py",
                  "--check-evidence", k2 / "check.json", "--out", k2 / "request2x.json")
check("a file other than the tested one cannot be sent to the checker", rc == 2 and not (k2 / "request2x.json").exists(), text)

# ------------------------------------------------------------------ 10. the one-button rehearsal and the overdue alert
PLAN = json.loads((CONTROL / "job" / "rehearsal.json").read_text(encoding="utf-8"))
G.update(ROBOT, G_REHEARSABLE="yes")      # from here on, runs are started by the rehearsal


def play(stage, spoil=None):
    """Move every run in the plan through the same scripts, and judge each step. spoil = a step to get wrong."""
    led, lines, runs, n_ok = fresh("ledger"), fresh("lines") / "lines.txt", {}, 0
    for n, s in enumerate(PLAN[stage], 1):
        run_id, conclusion, i = str(7000 + n), "success", s.get("inputs", {})
        if s["do"] == "rerun":
            run_id, conclusion = runs[s["of"]], "failure"
        elif "work_id" in i:
            t = Attempt(led, i["work_id"], i["attempt"], "fixture-correct" if spoil == n else i["candidate_source"], run_id)
            if t.admit() != 0:
                t.close(admit="failure", build="skipped", check="skipped", review="skipped", keep="skipped", O_ADMIT_REFUSAL=t.refusal)
            elif s["do"] == "cancel":
                t.close(build="cancelled", check="skipped", review="skipped", keep="skipped")
            else:
                t.build(); t.check()
                if t.status != "CANDIDATE_PASSED":
                    t.close(review="skipped", keep="skipped")
                elif stage == "A":
                    t.close(review="failure", keep="skipped")
                else:
                    t.review(call2={"verdict": "FAIL", "failed_clauses": ["C9"], "disputed_tests": [], "notes": "P-999"}
                             if t.source == "fixture-sneaky" else PASS2)
                    if t.verdict == "PASS":
                        t.keep()
                    t.close(keep="success" if t.verdict == "PASS" else "skipped")
        runs[n] = run_id
        rc, _, text = run("controller.py", "rehearsal-judge", "--control", CONTROL, "--stage", stage, "--step", n,
                          "--ledger", led, "--run-id", run_id, "--conclusion", conclusion, "--before", "x", "--after", "x", "--lines", lines)
        if rc != 0:
            break
        n_ok += 1
    rc, outs, _ = run("controller.py", "rehearsal-report", "--control", CONTROL, "--stage", stage, "--run-id", "7999", "--lines", lines, "--ledger", led)
    return led, n_ok, rc, outs["title"], base64.b64decode(outs["body_b64"]).decode("utf-8")


for stage in ("A", "B"):
    led, n_ok, rc, title, body = play(stage)
    check("stage %s rehearsal: all %d steps match the plan, with one plain result" % (stage, len(PLAN[stage])),
          rc == 0 and n_ok == len(PLAN[stage]) and title.endswith("rehearsal: PASSED") and body.startswith("PASSED."), body)
    rc, _, text = run("controller.py", "notices", "--ledger", led, "--max-age-hours", "48")
    check("stage %s rehearsal: its runs give no separate notices" % stage, rc == 0 and text.strip() == "", text)
led, n_ok, rc, title, body = play("A", spoil=3)
check("a rehearsal step that goes wrong stops it there and says so",
      rc == 1 and n_ok == 2 and title.endswith("DID NOT PASS") and "3. " in body and "NOT AS EXPECTED" in body, body)
rc, _, text = run("controller.py", "rehearsal-report", "--control", CONTROL, "--stage", "A", "--run-id", "7999", "--lines", TMP / "none.txt", "--ledger", TMP / "none")
check("a rehearsal with no results is not a pass", rc == 1, text)
rc, _, text = run("controller.py", "rehearsal-judge", "--control", CONTROL, "--stage", "A", "--step", "6", "--ledger", led, "--run-id", "7003",
                  "--conclusion", "failure", "--before", "x", "--after", "y", "--lines", TMP / "none.txt")
check("a re-run that changes the record fails the rehearsal", rc == 1 and "the record changed" in text, text)

d = fresh("overdue")


def ago(minutes):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 60 * minutes))


rows = [{"id": 8001, "name": "trial", "status": "in_progress", "created_at": ago(330), "run_started_at": ago(330)},
        {"id": 8002, "name": "trial", "status": "in_progress", "created_at": ago(100), "run_started_at": ago(100)},
        {"id": 8003, "name": "trial", "status": "pending", "created_at": ago(300), "run_started_at": None},
        {"id": 8004, "name": "trial", "status": "in_progress", "created_at": ago(9000), "run_started_at": ago(5)},
        {"id": 8006, "name": "watchdog", "status": "pending", "created_at": ago(330), "run_started_at": ago(330)},
        {"id": 8005, "name": "trial", "status": "completed", "created_at": ago(400), "run_started_at": ago(400)}]
(d / "runs-in_progress.json").write_text(json.dumps({"workflow_runs": rows}), encoding="utf-8")
(d / "runs-queued.json").write_text(json.dumps({"workflow_runs": rows[:1]}), encoding="utf-8")
rc, _, text = run("controller.py", "overdue", "--limits", CONTROL / "limits.json", "--dir", d)
lines = text.strip().splitlines()
check("overdue: a stuck run and a stuck waiting run are each named once; a live, a re-run and a finished one, and the hourly sweep waiting its turn, are not",
      rc == 0 and [l.split("\t")[0] for l in lines] == ["8001", "8003"] and all(l.count("\t") == 2 for l in lines), text)
# The time limits along the longest path of a trial must fit inside the overdue limit, or a healthy run would be reported.
workflows = ROOT / ("wf-draft" if (ROOT / "wf-draft").exists() else ".github/workflows")
for workflow, jobs in (("trial.yml", 8), ("job.yml", 16)):
  minutes = {}
  for line in (workflows / workflow).read_text(encoding="utf-8").split("\njobs:\n")[1].splitlines():
    if line.startswith("  ") and not line.startswith("   ") and line.endswith(":"):
        job = line.strip()[:-1]
    elif line.startswith("    timeout-minutes: "):
        minutes[job] = int(line.split(": ")[1])
  longest = sum(minutes.values())
  check("the longest a run of %s can take (%d minutes) is inside the overdue limit" % (workflow, longest),
      len(minutes) == jobs and longest < LIMITS["overdue_minutes"], minutes)


# ------------------------------------------------------------------ 11. keys, costs, and the builder's two logs
for name, data in [("whole", "x " + DUMMY + " y"), ("a long part of it", DUMMY[3:24]), ("split over lines", DUMMY[:12] + "\n" + DUMMY[12:]),
                   ("in base64", b64(b"ab" + DUMMY.encode())), ("in hexadecimal", DUMMY.encode().hex()), ("backwards", DUMMY[::-1]),
                   ("written as JSON escapes", "".join("\\u%04x" % ord(c) for c in DUMMY)), ("another key", "sk-ant-api03-" + "Q" * 30),
                   ("another OpenAI key", "sk-proj-" + "Q" * 30)]:
    check("a key is found in a reply: " + name, ai_io.holds_key(data, DUMMY))
check("ordinary text holds no key", not ai_io.holds_key(GOOD + json.dumps(EXPECTED_ANSWERS), DUMMY))
check("a pasted key with a space, a line break or a missing part is not used", ai_io.usable_key(DUMMY)
      and not any(ai_io.usable_key(k) for k in ("", "short", DUMMY + "\n", DUMMY[:9] + " " + DUMMY[9:])))
check("the longest assignment allowed fits the longest request allowed, with every character doubled and 3,000 bytes for the client's own words",
      2 * LIMITS["builder"]["prompt_max_bytes"] + 3000 <= LIMITS["builder"]["request_max_bytes"])
check("the most one builder call can cost is $5.40, and one checker call $0.57",
      MOST["micro_usd"] == 5400000 and ai_io.most(LIMITS, "checker")["micro_usd"] == 570000)
check("cached input is not charged twice", ai_io.openai_usage({"input_tokens": 100, "input_tokens_details": {"cached_tokens": 40}, "output_tokens": 5})
      == {"input": 60, "cached": 40, "cache_write": 0, "output": 5})

ASK = 'INFO codex_otel.log_only: event.name="codex.api_request" duration_ms=5 http.response.status_code=%s attempt=0 endpoint="/responses"'
FAIL = ASK + ' error.message="%s"'
DONE = 'INFO codex_otel.log_only: event.name="codex.sse_event" event.kind=response.completed input_token_count=1'
START = ['{"type":"thread.started","thread_id":"t"}', '{"type":"turn.started"}']
SAID = '{"type":"item.completed","item":{"id":"item_0","type":"agent_message","text":"x"}}'
END = '{"type":"turn.completed","usage":{"input_tokens":2000,"cached_input_tokens":0,"cache_write_input_tokens":0,"output_tokens":1500,"reasoning_output_tokens":700}}'


def builder_run(out_lines, err_lines, reply=b"{}", rc=0, ended="", key="dummy-openai-key-0000--test"):
    f = {"rc": rc, "ended": "", "calls": 0, "answered": 0, "finished": 0, "statuses": [], "words": [], "usage": [], "bad_item": "",
         "out": [(l + "\n").encode() for l in out_lines], "err": [(l + "\n").encode() for l in err_lines]}
    for l in err_lines:
        codex_run.read_request(f, l)
    for l in out_lines:
        codex_run.read_event(f, l)
    f["ended"] = f["ended"] or ended
    why, calls = codex_run.judge(f, reply, key, LIMITS)
    return why, [c["known"] for c in calls], sum(c["micro_usd"] for c in calls)


def tool(kind):
    return '{"type":"item.started","item":{"id":"item_1","type":"%s"}}' % kind


good = START + [SAID, END]
check("builder: one call and one text reply is used, at its real cost", builder_run(good, [ASK % 200, DONE]) == ("", [True], 76000), builder_run(good, [ASK % 200, DONE]))
for kind in ("command_execution", "file_change", "mcp_tool_call", "tool_call", "function_call_output", "web_search", "collab_tool_call", "sub_agent_activity",
             "todo_list", "hook_prompt", "something_new"):
    check("builder: %s in the event log is refused" % kind, builder_run(START + [tool(kind)], [ASK % 200])[0] == "FORBIDDEN_TOOL_USED")
check("builder: a line that cannot be read is refused", builder_run(START + ["hello"], [ASK % 200])[0] == "FORBIDDEN_TOOL_USED")
for name, args, want in [
        ("a second call", dict(out_lines=START, err_lines=[ASK % 200, DONE, ASK % 200]), ("SECOND_CALL", [False, False], 10800000)),
        ("a call that was not logged", dict(out_lines=good, err_lines=[]), ("CALLS_NOT_COUNTED", [False], 5400000)),
        ("the key in the reply", dict(out_lines=good, err_lines=[ASK % 200, DONE], reply=b"dummy-openai-key-0000--test"), ("KEY_IN_REPLY", [True], 76000)),
        ("the key in the log", dict(out_lines=good, err_lines=[ASK % 200, DONE, "dummy-openai-key-0000--test"]), ("KEY_IN_REPLY", [True], 76000)),
        ("an empty reply", dict(out_lines=good, err_lines=[ASK % 200, DONE], reply=b" "), ("EMPTY_REPLY", [True], 76000)),
        ("a reply over the size limit", dict(out_lines=good, err_lines=[ASK % 200, DONE], reply=b"x" * 49153), ("OVERSIZED_REPLY", [True], 76000)),
        ("time ran out before an answer", dict(out_lines=START, err_lines=[], rc=-9, ended="time"), ("TIMEOUT", [False], 5400000)),
        ("time ran out during the answer", dict(out_lines=START, err_lines=[ASK % 200], rc=-9, ended="time"), ("REPLY_CUT_OFF", [False], 5400000)),
        ("a bad key", dict(out_lines=START, err_lines=[FAIL % (401, "unexpected status 401 Unauthorized: Incorrect API key provided")], rc=1), ("BAD_KEY", [True], 0)),
        ("a rate limit", dict(out_lines=START, err_lines=[FAIL % (429, "http 429: rate_limit_exceeded")], rc=1), ("RATE_LIMIT", [True], 0)),
        ("a server fault, which the software words as high demand", dict(out_lines=START + ['{"type":"error","message":"currently experiencing high demand"}'],
                                                                         err_lines=[FAIL % (500, "http 500")], rc=1), ("SERVICE_FAULT", [False], 5400000)),
        ("a dropped answer", dict(out_lines=START + ['{"type":"turn.failed","error":{"message":"stream disconnected before completion: x"}}'], err_lines=[ASK % 200], rc=1),
         ("DROPPED_CONNECTION", [False], 5400000)),
        ("the software would not start", dict(out_lines=[], err_lines=["Error: unknown configuration field"], rc=1), ("CLIENT_FAULT", [False], 5400000))]:
    got = builder_run(**args)
    check("builder: %s is %s" % (name, want[0]), got == want, got)
fake = TMP / "fake_client.py"
fake.write_text("import sys,time\nfor n in range(2):\n    print(%r, file=sys.stderr, flush=True)\ntime.sleep(30)\n" % (ASK % 200))
begun = time.time()
f = codex_run.watch([sys.executable, str(fake)], dict(os.environ), str(TMP), str(fake), 25)
check("builder: the software is ended as soon as a second call is seen", f["ended"] == "second" and f["calls"] == 2 and time.time() - begun < 15, f)
f = codex_run.watch([sys.executable, "-c", "import time; time.sleep(30)"], dict(os.environ), str(TMP), str(fake), 2)
check("builder: the software is ended at the time limit", f["ended"] == "time", f)
check("a tool is seen wherever it is put", codex_run.offered({"tools": [{"type": "function", "name": "shell"}]}) == ["shell"]
      and "web_search" in codex_run.offered({"tools": [], "input": [{"type": "additional_tools", "tools": [{"type": "web_search"}]}]})
      and codex_run.offered({"tools": [], "input": [{"type": "message", "role": "user", "content": []}]}) == [])
named = {w for table in (drill.BUILDER, drill.CHECKER, drill.PACK) for w in (row[2] for row in table)} | {row[1] for row in drill.KEYS}
check("every reason the drill expects has plain words", all(w in ai_io.AI_REASONS for w in named - {""}))
L = fresh("ledger")
GOOD_CALLS = {"O_OPENAI_CALLS_B64": b64(json.dumps([ai_io.free(LIMITS, "key-openai")]).encode()),
              "O_ANTHROPIC_CALLS_B64": b64(json.dumps([ai_io.free(LIMITS, "key-anthropic")]).encode())}
for run_id, env, ok, words in [("61", dict(GOOD_CALLS, R_OPENAI="success", R_ANTHROPIC="success"), "yes", "BOTH KEYS WORK"),
                               ("62", dict(GOOD_CALLS, R_OPENAI="failure", R_ANTHROPIC="success", O_OPENAI_REASON="OPENAI_BAD_KEY"), "no", "The other key works."),
                               ("63", {"R_OPENAI": "cancelled", "R_ANTHROPIC": "failure"}, "no", "at most")]:
    rc, outs, text = run("controller.py", "key-record", "--ledger", L, "--limits", CONTROL / "limits.json", "--run-id", run_id, "--sha", SHA, env=env)
    body = base64.b64decode(outs.get("body_b64", "")).decode()
    check("key check %s: recorded, and says %s" % (run_id, words), rc == 0 and outs.get("ok") == ok and words in body and "Known to be spent since" in body
          and (L / "keychecks" / (run_id + ".json")).exists() and not (L / "attempts").exists(), body)

# ------------------------------------------------------------------ 12. a second job, as a pack
G.update(G_ACTOR=OWNER, G_TRIGGERING_ACTOR=OWNER, G_REHEARSABLE="no")
PACK_FILE = CONTROL / "practice" / "pack.json"
PACK_DATA = PACK_FILE.read_bytes()
PACK_ID = hashlib.sha256(PACK_DATA).hexdigest()


def pack_check(data, pack_id=None):
    f = fresh("pack") / "pack.json"
    if data is not None:
        f.write_bytes(data)
    rc, outs, _ = run("controller.py", "pack-check", "--file", f, "--limits", CONTROL / "limits.json",
                      env={"PACK": hashlib.sha256(data).hexdigest() if pack_id is None else pack_id})
    return (outs if rc == 0 else outs.get("stop_reason", ""))


def with_pack(change, **kwargs):
    pack = json.loads(PACK_DATA)
    change(pack)
    return pack_check(json.dumps(pack, **kwargs).encode("utf-8"))


got = pack_check(PACK_DATA, "  " + PACK_ID.upper() + " ")
check("a pack is found by its id, even if the id was pasted with spaces or capitals", isinstance(got, dict) and got["pack_id"] == PACK_ID and got["work"] == "W-0900", got)
check("a pack changed by one character is refused", pack_check(PACK_DATA.replace(b"invented", b"Invented", 1), PACK_ID) == "PACK_CHANGED")
check("part of an id, and an id that names no pack, are refused", pack_check(PACK_DATA, PACK_ID[:40]) == "PACK_ID_BAD" and pack_check(None, PACK_ID) == "PACK_NOT_FOUND")
CARD = json.loads(json.loads(PACK_DATA)["files"]["job.json"])
for name, change in [
        ("holds a file outside its own list", lambda p: p["files"].update({"../checks/controller.py": "x"})),
        ("holds a file of another kind", lambda p: p["files"].update({"fixtures/run.sh": "x"})),
        ("lacks its tests", lambda p: p["files"].pop("tests.py")),
        ("lacks a ready-made file it names", lambda p: p["files"].pop("fixtures/reference_stock.py")),
        ("has another form", lambda p: p.update(form=2)), ("has an extra part", lambda p: p.update(limits={})),
        ("uses the number of the built-in work", lambda p: p["files"].update({"job.json": json.dumps(dict(CARD, work="W-0001"))})),
        ("uses a number of another kind", lambda p: p["files"].update({"job.json": json.dumps(dict(CARD, work="A-01"))})),
        ("is not plain text", lambda p: p["files"].update({"objective.md": "caf\u00e9"}))]:
    check("a pack that %s is refused, even with a matching id" % name, with_pack(change) == "PACK_NOT_USABLE", with_pack(change))
check("a pack with the same name twice is refused", pack_check(PACK_DATA.replace(b'"form":1', b'"form":1,"form":1')) == "PACK_NOT_USABLE")

CTL = fresh("second-job")
shutil.copytree(CONTROL, CTL / "control")
rc, _, text = run("controller.py", "place-pack", "--control", CTL / "control", env={"PACK": "0" * 64, "PACK_B64": got["pack_b64"]})
check("a pack handed on under another id is not put in place", rc != 0 and (CTL / "control/job/fixtures/reference_correct.py").exists(), text)
rc, _, text = run("controller.py", "place-pack", "--control", CTL / "control", env={"PACK": PACK_ID, "PACK_B64": got["pack_b64"]})
check("the pack replaces the rehearsal job, and nothing of the rehearsal job stays", rc == 0 and not (CTL / "control/job/rehearsal.json").exists()
      and {p.name for p in (CTL / "control/job/fixtures").iterdir()} == {"reference_stock.py", "wrong_at_most.py", "wrong_ignores_out.py"}, text)
_, _, text = run("controller.py", "manifest", "--root", CTL)
check("the run's fingerprint covers the job pack as well as the controller", text.strip() != MANIFEST and len(text.strip()) == 64)
BUILT_IN, CONTROL, MANIFEST = CONTROL, CTL / "control", text.strip()
JOB = json.loads((CONTROL / "job" / "expectations.json").read_text(encoding="utf-8"))
EXPECTED_ANSWERS = {q: spec["expected"] for q, spec in JOB["review_call1"].items()}
G["PACK"] = PACK_ID
for source, spec in JOB["calibration"].items():
    d = fresh("calibration")
    rc, _, text = run("controller.py", "fixture-reply", "--control", CONTROL, "--source", source, "--nonce", "calibration")
    (d / "reply.json").write_text(text, encoding="utf-8", newline="\n")
    run("validate_reply.py", "--reply", d / "reply.json", "--nonce", "calibration", "--allowed", CONTROL / "job" / "allowed.json", "--limits", CONTROL / "limits.json", "--out-dir", d)
    tests_json(d)
    rc, _, text = run("controller.py", "calibration-verdict", "--control", CONTROL, "--source", source, "--dir", d)
    check("the second job's tests treat %s as they should" % source, rc == 0, text)
rc, _, text = run("controller.py", "calibration-names", "--control", CONTROL)
check("the calibration plays exactly this job's own files", text.split() == list(JOB["calibration"]), text)


def stock_reply(t, name=None, **changes):
    content = (CONTROL / "job" / "fixtures" / (name or "reference_stock.py")).read_text(encoding="ascii")
    return json.dumps(dict({"nonce": t.nonce, "path": "stock.py", "content": content, "untested": "Not run."}, **changes)).encode("utf-8")


ONE = {"O_BUILD_CALLS_B64": b64(json.dumps([BUILDER_CALL]).encode())}
L = fresh("ledger")
p1 = Attempt(L, "W-0900", "next", "codex", 9001)
check("the second job is admitted as attempt 1", p1.admit() == 0 and p1.n == "1", p1.refusal)
check("the record says which pack was used", json.loads((L / "attempts/W-0900/1/started.json").read_text())["pack"] == PACK_ID)
p1.build(raw=stock_reply(p1, "wrong_ignores_out.py")); p1.check(); p1.close(review="skipped", keep="skipped", **ONE)
check("a wrong file: refused by the tests, and a second attempt follows by itself", p1.outcome == "REFUSED_TESTS" and p1.again == "yes", (p1.outcome, p1.again))
p2 = Attempt(L, "W-0900", "next", "codex", 9001)
check("the second attempt is admitted in the same run", p2.admit() == 0 and p2.n == "2", p2.refusal)
rc, _, prompt = run("controller.py", "codex-prompt", "--control", CONTROL, "--work", "W-0900", "--attempt", p2.n, "--nonce", p2.nonce, "--feedback", p2.feedback)
told = prompt.partition("FEEDBACK FROM THE PREVIOUS ATTEMPT")[2]
check("attempt 2 is given the plain reason", rc == 0 and "it did not do what these clauses" in told and "- C1: a wrong reply" in told and "- C2: a wrong reply" in told, told)
hidden = [w for w in JOB["tests"] if w in prompt] + [s["says"] for s in JOB["tests"].values() if s["says"] in prompt]
hidden += [w for w in ("tins", "jars", "lids", "random", "assert m", "wrong_ignores", "reference") if w in prompt]
check("attempt 2 is told no test, no test's number, nothing a test uses, and no ready-made file", not hidden, hidden)
p2.build(raw=stock_reply(p2)); p2.check(); p2.review()
copy = fresh("ledger-copy")
shutil.copytree(L, copy, dirs_exist_ok=True)
rc, text = p2.keep(ledger=copy, PACK="0" * 64)
check("keep refuses a file made for another pack", rc == 2 and "PACK" in text and not (copy / "accepted").exists(), text)
rc, text = p2.keep(**ONE)
p2.close(**ONE)
good_file = (CONTROL / "job/fixtures/reference_stock.py").read_text(encoding="ascii")
kept = (L / "accepted/W-0900/stock.py").read_bytes() if rc == 0 else b""
check("the corrected file is accepted", rc == 0 and p2.outcome == "KEPT" and kept == base64.b64decode(p2.env["O_CANDIDATE_B64"]) and p2.again == "no", text)
check("the one notice says accepted, names the file and its fingerprint, and tells of the first attempt", p2.title.endswith("W-0900 attempt 2: ACCEPTED")
      and hashlib.sha256(kept).hexdigest() in p2.body and "THE ATTEMPT BEFORE IT, in this same run: " in p2.body and "- C1: stock_left" in p2.body, p2.body)
check("its cost covers both attempts", "OpenAI: $0.1520 for 2 calls" in p2.body and "Known to be spent since this project was set up: " in p2.body, p2.body)
rc, _, text = run("controller.py", "notices", "--ledger", L, "--max-age-hours", "48")
check("a run with two attempts has one notice, that of its last attempt", [l.split("\t")[1] for l in text.strip().splitlines()] == [p2.title], text)
p3 = Attempt(L, "W-0900", "next", "codex", 9002)
p3.admit()
p3.close(admit="failure", build="skipped", check="skipped", review="skipped", keep="skipped", O_ADMIT_REFUSAL=p3.refusal)
check("the same button pressed again: refused as already accepted, and nothing is spent", p3.refusal == "ALREADY_ACCEPTED" and p3.outcome == "NOT_STARTED"
      and "nothing. No paid AI was called." in p3.body and p3.again == "no", p3.body)
box = fresh("exchange")
rc, _, text = run("controller.py", "handover", "--ledger", L, "--work", "W-0900", "--run-id", "9002", "--out", box)
said = json.loads((box / "results/W-0900/summary.json").read_text()) if rc == 0 else {}
check("the hand-over holds the exact accepted file, its fingerprint and the pack's id", said.get("accepted") is True and said["pack"] == PACK_ID
      and (box / "results/W-0900/accepted/stock.py").read_bytes() == kept and hashlib.sha256(kept).hexdigest() == said["file_sha256"], text)
(copy / "accepted").exists() or shutil.copytree(L / "accepted", copy / "accepted")
(copy / "accepted/W-0900/stock.py").write_bytes(kept + b"\n")
rc, _, text = run("controller.py", "handover", "--ledger", copy, "--work", "W-0900", "--run-id", "9002", "--out", fresh("exchange"))
check("a file on record that is not the accepted one is not handed over", rc != 0, text)

L = fresh("ledger")
q1 = Attempt(L, "W-0900", "next", "codex", 9101)
q1.admit(); q1.close(build="failure", check="skipped", review="skipped", keep="skipped", O_BUILD_REASON="OPENAI_NO_CREDIT",
                     O_BUILD_CALLS_B64=b64(json.dumps([ai_io.free(LIMITS, "builder")]).encode()))
check("a fault that is not the file's: no second attempt by itself, and the notice says what to do", q1.outcome == "BUILD_ERROR" and q1.again == "no"
      and "start the same job again with the same id" in q1.body, q1.body)
G["PACK"] = "1" * 64
q2 = Attempt(L, "W-0900", "next", "codex", 9102)
check("the same piece of work with another pack is refused", q2.admit() == 2 and q2.refusal == "PACK_DIFFERENT", q2.refusal)
G["PACK"] = PACK_ID
q3 = Attempt(L, "W-0900", "next", "codex", 9103)
q3.admit(); q3.build(raw=stock_reply(q3, content="import os\n" + good_file)); q3.check(); q3.close(review="skipped", keep="skipped", **ONE)
check("the second attempt also refused: the limit of two holds", q3.outcome == "REFUSED_VALIDATION" and q3.again == "no" and "The attempt limit is reached." in q3.body, q3.body)
q4 = Attempt(L, "W-0900", "next", "codex", 9104)
check("no third attempt", q4.admit() == 2 and q4.refusal == "ATTEMPT_LIMIT", q4.refusal)
L = fresh("ledger")
r1 = Attempt(L, "W-0900", "next", "codex", 9201)
r1.admit(); r1.build(raw=stock_reply(r1)); r1.check()
r1.review(call2={"verdict": "FAIL", "failed_clauses": ["C4"], "disputed_tests": [], "notes": "SECRETWORD in test T05"}); r1.close(keep="skipped", **ONE)
r2 = Attempt(L, "W-0900", "next", "codex", 9201)
r2.admit()
rc, _, prompt = run("controller.py", "codex-prompt", "--control", CONTROL, "--work", "W-0900", "--attempt", r2.n, "--nonce", r2.nonce, "--feedback", r2.feedback)
check("refused by the checker: attempt 2 is told the clause, and never the checker's own words", r1.again == "yes" and "- C4" in prompt.partition("FEEDBACK FROM")[2]
      and "passed the fixed tests, but the checker" in prompt and "SECRETWORD" not in prompt and "T05" not in prompt, prompt[-400:])
r2.close(admit="cancelled", build="skipped", check="skipped", review="skipped", keep="skipped", O_BUILD_CALLS_B64="")
CONTROL = BUILT_IN
L = fresh("ledger")
del G["PACK"]
CONTROL = CTL / "control"
v1 = Attempt(L, "W-0900", "next", "codex", 9301)
v1.admit()
CONTROL = BUILT_IN
run("controller.py", "vanish", "--ledger", L, "--control", CONTROL, "--work", "W-0900", "--attempt", "1", "--run-status", "completed")
check("a run of a pack that vanished is closed by the hourly sweep, which never has the pack", v1.record().get("outcome") == "VANISHED"
      and "at most $5.4000" in v1.record()["notice_body"] and "promise" not in v1.record()["notice_body"].lower(), v1.record().get("notice_body"))
u = Attempt(L, "UNKNOWN", "next", "codex", 9302)
u.close(preflight="failure", admit="skipped", build="skipped", check="skipped", review="skipped", keep="skipped", O_STOP_REASON="PACK_NOT_FOUND")
check("an id that names no pack: one plain notice, nothing counted", u.outcome == "NOT_STARTED" and "no job pack with this id" in u.body and u.again == "no", u.body)

shutil.rmtree(TMP, ignore_errors=True)
failed = results.count(False)
print("\nDESK CHECK: %d checks, %d did not match." % (len(results), failed))
sys.exit(1 if failed else 0)
