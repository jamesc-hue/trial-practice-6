#!/usr/bin/env python3
"""Fixed code around the independent check. It builds the two requests and checks the two replies.

The checker is a fresh model call with no tools, no memory and no power to write anything.
This file never talks to the network: review.sh sends the request this file writes and hands
back the reply for this file to check.

  request1   objective and example only (no file, no tests): the job's fixed questions
  check1     the reply to request1, compared with the answers the fixed tests assume
  request2   objective, file rules, the exact file, the fixed tests and their results
  check2     the reply to request2: PASS, FAIL or TEST_DISPUTE
  outputs    hand the result to the next jobs

Exit codes: 0 = a usable reply was recorded, anything else = stop, with the reason in a file.
Nothing is ever sent again: a second send could be charged twice.
The verdict is tied to the file by this software, not by the checker's say-so: the request is
built from the exact bytes of the file and the fingerprint of those bytes is recorded with the reply.
"""
import argparse
import base64
import hashlib
import json
import os
import pathlib
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ai_io      # noqa: E402

REASON_FILE = ""
VERDICTS = ["PASS", "FAIL", "TEST_DISPUTE"]


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def read_text(path):
    return pathlib.Path(path).read_text(encoding="utf-8")


def write_json(path, obj):
    pathlib.Path(path).write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def no_duplicate_keys(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def stop(message, reason="NONSENSE_REPLY"):
    if REASON_FILE:
        pathlib.Path(REASON_FILE).write_text("ANTHROPIC_" + reason, encoding="ascii")
    print("STOP review: " + message)
    sys.exit(2)


def body(control, system_file, user_text, schema):
    settings = read_json(control / "limits.json")["review"]
    return {
        "model": settings["model"],
        "max_tokens": settings["max_tokens"],
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": settings["effort"], "format": {"type": "json_schema", "schema": schema}},
        "system": read_text(control / "prompts" / system_file).strip().replace("{{LOOK_FOR}}", ";\n".join(
            "- " + x for x in read_json(control / "job" / "job.json")["look_for"]) + "."),
        "messages": [{"role": "user", "content": user_text}],
    }


def save_request(control, path, request):
    data = json.dumps(request, sort_keys=True).encode("utf-8")
    if len(data) > read_json(control / "limits.json")["review"]["request_max_bytes"]:
        stop("the request is longer than the limit its cost was worked out for")
    pathlib.Path(path).write_bytes(data)
    print("request written: %d bytes, fingerprint %s" % (len(data), sha256_hex(data)))


def reply_object(a, limits):
    """Return (the JSON object the checker wrote, facts about the reply), or stop with a plain reason.
    The call was written down at its maximum before it was sent. Here it gets its real cost."""
    global REASON_FILE
    REASON_FILE = a.reason
    path = pathlib.Path(a.response)
    data = path.read_bytes() if path.exists() else b""
    code, curl_exit = int(a.http_status) if a.http_status.isdigit() else 0, int(a.curl_exit)
    if ai_io.holds_key(data, os.environ.get("AI_KEY", "")):
        path.unlink()
        stop("a key was found in the reply. The reply was thrown away", "KEY_IN_REPLY")
    why = ai_io.http_reason(code, curl_exit, data.decode("utf-8", "replace"))
    if why:
        if why == "NOT_REACHED" or (curl_exit == 0 and 400 <= code < 500):
            ai_io.settle(a.calls, ai_io.free(limits, "checker"))
        kind = re.search(rb'"type"\s*:\s*"([a-z_]{1,40}_error)"', data)
        stop("no usable answer from the service (status %d, %s)" % (code, kind.group(1).decode() if kind else "no error name"), why)
    if not data.strip():
        stop("the reply was empty", "EMPTY_REPLY")
    try:
        resp = json.loads(data.decode("utf-8"), object_pairs_hook=no_duplicate_keys)
    except ValueError:
        stop("the reply was not readable")
    if not isinstance(resp, dict) or resp.get("type") != "message":
        stop("the reply was not a message")
    call = ai_io.exact(limits, "checker", ai_io.anthropic_usage(resp.get("usage")))
    ai_io.settle(a.calls, call)
    if resp.get("model") != limits["review"]["model"]:
        stop("the reply came from a different model than the one named in limits.json", "WRONG_MODEL")
    reason = resp.get("stop_reason")
    if reason != "end_turn":
        stop("the checker did not finish normally (%s)" % (reason if isinstance(reason, str) and reason.isidentifier() else "unknown"),
             {"max_tokens": "REPLY_TOO_LONG", "refusal": "AI_DECLINED"}.get(reason, "NONSENSE_REPLY"))
    content = resp.get("content") if isinstance(resp.get("content"), list) else []
    texts = [b.get("text") for b in content if isinstance(b, dict) and b.get("type") == "text"]
    if not texts or not isinstance(texts[-1], str) or not texts[-1].strip():
        stop("the reply held no text", "EMPTY_REPLY")
    try:
        obj = json.loads(texts[-1], object_pairs_hook=no_duplicate_keys)
    except ValueError:
        stop("the reply text was not one JSON object")
    if not isinstance(obj, dict):
        stop("the reply text was not one JSON object")
    facts = {
        "model": resp.get("model"),
        "message_id": resp.get("id") if isinstance(resp.get("id"), str) else "",
        "cost": call,
        "response_sha256": sha256_hex(data),
    }
    return obj, facts


# ---------------------------------------------------------------- call 1

def questions(control):
    return read_json(control / "job" / "expectations.json")["review_call1"]


def cmd_request1(a):
    control = pathlib.Path(a.control)
    qs = questions(control)
    scenario = read_json(control / "job" / "scenario.json")
    lines = ["OBJECTIVE", read_text(control / "job" / "objective.md").strip(), "",
             "EXAMPLE (invented data)", json.dumps(scenario["example"], indent=1), "",
             scenario["about"], "", "QUESTIONS"]
    for q in sorted(qs):
        lines.append("%s  %s  Answer with one of: %s" % (q, qs[q]["text"], ", ".join(qs[q]["answers"])))
    schema = {
        "type": "object",
        "properties": {q: {"type": "string", "enum": qs[q]["answers"]} for q in sorted(qs)},
        "required": sorted(qs),
        "additionalProperties": False,
    }
    save_request(control, a.out, body(control, "review_call1.md", "\n".join(lines), schema))


def cmd_check1(a):
    control = pathlib.Path(a.control)
    qs = questions(control)
    obj, facts = reply_object(a, read_json(control / "limits.json"))
    if sorted(obj) != sorted(qs) or any(obj[q] not in qs[q]["answers"] for q in qs):
        stop("call 1 did not answer every question from the listed answers")
    mismatches = sorted(q for q in qs if obj[q] != qs[q]["expected"])
    facts.update({
        "request_sha256": sha256_hex(pathlib.Path(a.request).read_bytes()),
        "answers": {q: obj[q] for q in sorted(qs)},
        "expected": {q: qs[q]["expected"] for q in sorted(qs)},
        "mismatches": mismatches,
        "unclear": [q for q in mismatches if obj[q] == "OBJECTIVE_DOES_NOT_SAY"],
        "disputed_tests": sorted({t for q in mismatches for t in qs[q]["tests"]}),
        "agree": not mismatches,
    })
    write_json(a.out, facts)
    print("call 1: " + ("the checker reads the objective the same way as the fixed tests"
                        if not mismatches else "DISAGREEMENT on " + ", ".join(mismatches)))


# ---------------------------------------------------------------- call 2

def ids(control):
    exp = read_json(control / "job" / "expectations.json")
    return exp["clauses"], sorted(exp["tests"])


def cmd_request2(a):
    control = pathlib.Path(a.control)
    candidate = pathlib.Path(a.candidate).read_bytes()
    check = read_json(a.check_evidence)
    tests = check.get("tests", {})
    if (check.get("validate", {}).get("canonical_sha256") != sha256_hex(candidate)
            or tests.get("candidate_sha256") != sha256_hex(candidate) or tests.get("passed") is not True):
        stop("the file handed to the checker is not the file that passed the fixed tests")
    allowed = read_json(control / "job" / "allowed.json")
    clauses, test_ids = ids(control)
    lines = ["OBJECTIVE", read_text(control / "job" / "objective.md").strip(), "",
             "FILE RULES ALREADY ENFORCED BY SOFTWARE",
             "Only these top-level functions: " + "; ".join("%s(%s)" % (n, ", ".join(p)) for n, p in allowed["functions"].items()) + ".",
             "No imports, classes, lambdas, nested functions, try, with or attribute assignment.",
             "Built-in names allowed: " + ", ".join(allowed["builtins"]),
             "Method names allowed: " + ", ".join(allowed["methods"]),
             "Constants allowed: " + (json.dumps(allowed["text_constants"] + allowed["number_constants"]) if "text_constants" in allowed else "plain text and numbers"), "",
             "THE FILE UNDER CHECK (untrusted text between the two marker lines)",
             "=====BEGIN FILE=====", candidate.decode("ascii").rstrip("\n"), "=====END FILE=====", "",
             "THE FIXED TESTS (written before the file existed)",
             "=====BEGIN TESTS=====", read_text(control / "job" / "tests.py").rstrip("\n"), "=====END TESTS=====", "",
             "RESULTS OF THE FIXED TESTS ON THIS FILE",
             json.dumps(tests.get("results", {}), sort_keys=True), "",
             "Give your verdict on the file under check."]
    schema = {
        "type": "object",
        "properties": {
            "verdict": {"type": "string", "enum": VERDICTS},
            "failed_clauses": {"type": "array", "items": {"type": "string", "enum": clauses}},
            "disputed_tests": {"type": "array", "items": {"type": "string", "enum": test_ids}},
            "notes": {"type": "string"},
        },
        "required": ["verdict", "failed_clauses", "disputed_tests", "notes"],
        "additionalProperties": False,
    }
    save_request(control, a.out, body(control, "review_call2.md", "\n".join(lines), schema))


def cmd_check2(a):
    control = pathlib.Path(a.control)
    clauses, test_ids = ids(control)
    obj, facts = reply_object(a, read_json(control / "limits.json"))
    if sorted(obj) != ["disputed_tests", "failed_clauses", "notes", "verdict"]:
        stop("call 2 did not use the required form")
    verdict, failed, disputed, notes = obj["verdict"], obj["failed_clauses"], obj["disputed_tests"], obj["notes"]
    if (verdict not in VERDICTS or not isinstance(failed, list) or not isinstance(disputed, list)
            or not isinstance(notes, str) or any(c not in clauses for c in failed)
            or any(t not in test_ids for t in disputed)):
        stop("call 2 did not use the required form")
    consistent = {
        "PASS": not failed and not disputed,
        "FAIL": bool(failed) and not disputed,
        "TEST_DISPUTE": bool(disputed),
    }[verdict]
    if not consistent:
        stop("call 2 gave a verdict that does not match its own lists")
    facts.update({
        "request_sha256": sha256_hex(pathlib.Path(a.request).read_bytes()),
        "verdict": verdict,
        "failed_clauses": sorted(set(failed)),
        "disputed_tests": sorted(set(disputed)),
        "notes": notes[:2000],
        "candidate_sha256": sha256_hex(pathlib.Path(a.candidate).read_bytes()),
        "nonce": a.nonce,
        "manifest_sha256": a.manifest,
    })
    write_json(a.out, facts)
    print("call 2: " + verdict + (" " + ",".join(facts["failed_clauses"] + facts["disputed_tests"]) if verdict != "PASS" else ""))


def cmd_outputs(a):
    call1 = read_json(a.call1)
    call2 = read_json(a.call2) if a.call2 and pathlib.Path(a.call2).exists() else None
    if call1.get("agree") is not True:
        verdict, disputed = "TEST_DISPUTE", call1.get("disputed_tests", [])
    elif call2 is None:
        stop("call 2 has no recorded reply")
    else:
        verdict, disputed = call2["verdict"], call2.get("disputed_tests", [])
    evidence = {"call1": call1, "call2": call2, "verdict": verdict, "disputed_tests": disputed}
    target = os.environ.get("GITHUB_OUTPUT")
    lines = ["verdict=" + verdict,
             "evidence_b64=" + base64.b64encode(json.dumps(evidence, sort_keys=True).encode("utf-8")).decode("ascii")]
    if target:
        with open(target, "a", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
    else:
        print("\n".join("OUTPUT " + line for line in lines))
    print("review: " + verdict)


def main():
    if sys.version_info[:2] != (3, 12):
        sys.exit("STOP review: this check needs Python 3.12")
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, *args):
        sp = sub.add_parser(name)
        for arg in args:
            sp.add_argument("--" + arg, required=True)
        sp.set_defaults(fn=fn)

    add("request1", cmd_request1, "control", "out")
    add("check1", cmd_check1, "control", "request", "response", "http-status", "curl-exit", "calls", "reason", "out")
    add("request2", cmd_request2, "control", "candidate", "check-evidence", "out")
    add("check2", cmd_check2, "control", "request", "response", "http-status", "curl-exit", "calls", "reason", "candidate", "nonce", "manifest", "out")
    add("outputs", cmd_outputs, "call1", "call2")
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
