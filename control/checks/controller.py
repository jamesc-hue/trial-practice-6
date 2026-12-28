#!/usr/bin/env python3
"""Fixed controller logic: counting, stopping, keeping and closing.

Pure Python, standard library only. No network. No AI. The workflow file only moves data
between jobs; every decision is made here, by fixed code at the approved version.

Subcommands
  guard                who started the run, on which branch, at which version
  controls             the controls software can see: private project, branch rules
  inputs               every input the chosen work needs is present, before anything is counted
  manifest             one fingerprint for every fixed file under control/
  fixture-reply        wrap a rehearsal fixture in the reply form a builder must use
  codex-prompt         fill in the builder's assignment
  pack-reply           hand the builder's reply to the next job as data
  tests-verdict        turn sandbox output into a test result
  calibration-verdict  the fixed tests must refuse the wrong file and pass the right one
  calibration-reason   why the calibration stopped, for the notice
  calibration-names    the ready-made files of the job that is in place
  pack-check           is this the job pack that the owner's id stands for, and is it usable?
  place-pack           put that job pack in place of the rehearsal job, after checking it again
  handover             copy what the record holds about one piece of work, for the exchange
  check-outputs        hand the check results to the next jobs
  admit                count the attempt before any work starts, or refuse
  keep                 record an acceptance, only on full explicit success
  close                record any other ending (this code path cannot accept)
  open-attempts        list attempts that were started and never closed
  vanish               close an attempt whose run has gone
  notices              list recent recorded notices, so a missed notice can still be sent
  recorded-runs        list every run that left any record
  rehearsal-steps      list the fixed steps of one stage's rehearsal
  rehearsal-judge      did one step do what the plan says?
  rehearsal-report     one plain result for the whole rehearsal
  overdue              runs that have been going or waiting too long (reads only)
  install-check        the record branch starts exactly as reviewed, and holds nothing but key checks
  key-record           record a key check and what it cost, and say in plain words how it went
"""
import argparse
import base64
import calendar
import hashlib
import json
import os
import pathlib
import re
import secrets
import shutil
import sys
import time
import zlib

sys.dont_write_bytecode = True      # a stray cache file under control/ would change the fingerprint
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ai_io      # noqa: E402

RETRYABLE = {"REFUSED_VALIDATION", "REFUSED_TESTS", "REFUSED_REVIEW", "BUILD_ERROR",
             "REVIEW_ERROR", "INCOMPLETE", "VANISHED"}
JOBS = ("preflight", "admit", "build", "check", "review", "keep")
ID_RE = re.compile(r"^[A-Z][A-Z0-9]{0,7}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
RUN_RE = re.compile(r"^[0-9]{1,20}$")
PACK_RE = re.compile(r"^[0-9a-f]{64}$")
PACK_FILES = {"job.json", "objective.md", "allowed.json", "expectations.json", "scenario.json", "tests.py"}
JUDGED = {"REFUSED_VALIDATION", "REFUSED_TESTS", "REFUSED_REVIEW"}      # the file itself was at fault, so a second attempt can put it right

PLAIN = {
    "KEPT": "ACCEPTED. The file passed every fixed test and the independent check, and both "
            "were about the same exact file. It is stored in the record. Nothing has gone live.",
    "REFUSED_VALIDATION": "REFUSED. The builder's reply was not one permitted file. "
                          "Nothing was tested or accepted.",
    "REFUSED_TESTS": "REFUSED. The file failed the fixed tests. Nothing was accepted.",
    "REFUSED_REVIEW": "REFUSED. The file passed the fixed tests, but the independent check "
                      "found it does not meet the objective. Nothing was accepted.",
    "TEST_DISPUTE": "STOPPED: TEST DISPUTE. The independent check and a fixed test disagree. "
                    "Both versions are saved. Nothing was accepted.",
    "OBJECTIVE_UNCLEAR": "STOPPED: THE OBJECTIVE DOES NOT SAY. The independent check found a "
                         "question the objective leaves open. Nothing was accepted.",
    "BUILDER_STOPPED": "STOPPED BY THE BUILDER. The builder said the objective is unclear, and "
                       "wrote no file.",
    "BUILDER_BLOCKED": "STOPPED BY THE BUILDER. The builder said the file rules make the "
                       "objective impossible to meet, and wrote no file.",
    "BUILD_ERROR": "NO RESULT. The builder step failed before returning a file. "
                   "Nothing was accepted.",
    "REVIEW_ERROR": "NO RESULT. The independent check could not be completed. "
                    "Nothing was accepted.",
    "INCOMPLETE": "INCOMPLETE. The run was cancelled or interrupted. The attempt is counted. "
                  "Nothing was accepted.",
    "VANISHED": "VANISHED. The run ended without recording a result. The attempt is counted. "
                "Nothing was accepted.",
    "CONTROLLER_FAULT": "STOPPED: CONTROLLER FAULT. The checking machinery itself failed. "
                        "Nothing was accepted.",
    "NOT_STARTED": "NOT STARTED. A control refused the run before any work began. "
                   "Nothing was counted and nothing was accepted.",
}
WHO_DECIDES = {}
for _name in ("OBJECTIVE_UNCLEAR", "BUILDER_STOPPED"):
    WHO_DECIDES[_name] = ("WHO DECIDES: you. Only you can say what the objective should be. This piece of "
                          "work is blocked until then.")
for _name in ("TEST_DISPUTE", "BUILDER_BLOCKED", "CONTROLLER_FAULT"):
    WHO_DECIDES[_name] = ("WHO DECIDES: the AI Chief of Staff evaluator. There is nothing for you to decide. "
                          "This piece of work is blocked until the evaluator has decided and everything has "
                          "been tested again.")
RULE_TEXT = {
    "V01": "the reply was not exactly one JSON object within the size limit",
    "V02": "the reply did not have exactly the required fields",
    "V03": "the reply did not carry this run's reference",
    "V04": "the reply named a different file",
    "V05": "the file was not plain text within the size limits",
    "V06": "the file was not valid Python 3.12",
    "V07": "the file did not contain exactly the named functions",
    "V08": "the file used syntax or a constant that is not permitted",
    "V09": "the file used a name that is not permitted",
    "V10": "the file used a method that is not permitted",
    "V11": "the reply did not say what was untested",
}
REASON_TEXT = (
    ("PACK_ID_BAD", "the job id was not whole. It has 64 letters and digits. Copy it again and start a new run"),
    ("PACK_NOT_FOUND", "no job pack with this id is in the exchange project"),
    ("PACK_CHANGED", "the job pack is not the one this id stands for, so it was changed after it was approved"),
    ("PACK_NOT_USABLE", "the job pack is not in the required form"),
    ("PACK_DIFFERENT", "an earlier attempt at this piece of work used another job pack. A changed job needs a new work number"),
    ("EXCHANGE_KEY_NOT_SET", "the key to the exchange project is not stored where this step looks for it"),
    ("EXCHANGE_NOT_READABLE", "the exchange project could not be read. Its key may have run out"),
    ("HALT_IS_SET", "a halt is set, so every run is refused until you clear it (workflow owner-checks, choice clear-halt)"),
    ("ATTEMPT_LIMIT", "the attempt limit for this piece of work is reached"),
    ("ATTEMPT_NOT_NEXT", "that attempt number is not the next unused one"),
    ("ALREADY_ACCEPTED", "this piece of work was already accepted once"),
    ("NOT_RETRYABLE", "the previous attempt ended in a way that cannot be retried under the same work number"),
    ("PREVIOUS_ATTEMPT_NOT_CLOSED", "the previous attempt is not closed yet (the hourly check closes it)"),
    ("NO_NEW_DIAGNOSIS", "the last two attempts failed in the same way"),
    ("SOURCE_NOT_ALLOWED", "that source is not allowed for this piece of work"),
    ("UNKNOWN_WORK", "that piece of work is not on the fixed list"),
    ("LEDGER_INCONSISTENT", "the record does not add up"),
    ("BAD_INPUT", "an input was not in the expected form"),
    ("PIN_MISSING", "the approved version (APPROVED_CONTROLLER_SHA) is not set"),
    ("PIN_MISMATCH", "this is not the approved version of the controller"),
    ("NOT_MAIN", "the run was not started from the main branch"),
    ("WRONG_EVENT", "the run was started in a way that is not allowed"),
    ("RERUN_REFUSED", "this was a re-run, and re-runs are refused (start a new run instead)"),
    ("NON_OWNER_DISPATCH", "the run was started by someone other than the owner"),
    ("PROJECT_NOT_PRIVATE", "the project is not private"),
    ("BRANCH_RULES_MISSING", "a branch lock is missing"),
    ("CONTROLS_UNREADABLE", "the locks could not be read"),
    ("KEY_CHECK_NEEDED", "the newest key check for this version has not said that both keys work (workflow key-check)"),
    ("OPENAI_TOTAL_TOO_HIGH", "the OpenAI cost so far, plus the most one more attempt could cost, is over this trial's own limit"),
    ("SANDBOX_USER", "the sealed test area was not running as the user with no rights"),
    ("SANDBOX_ENV", "the sealed test area could see settings from outside"),
    ("SANDBOX_NETWORK", "the sealed test area could reach the network"),
    ("SANDBOX_WRITABLE", "the sealed test area could change its own folder"),
    ("SANDBOX_NOT_EMPTY", "a folder that must look empty inside the sealed test area was not empty (its name ends the code)"),
    ("SANDBOX_PROCESSES", "the sealed test area may see other programs"),
    ("SANDBOX_NOT_PROVED", "the sealed test area could not be set up, or gave no clear answer"),
    ("CALIBRATION_WRONG", "the fixed tests did not give the expected result on a ready-made file (its name ends the code)"),
)
PROBE_CODES = {   # what sandbox_main.py prints when a property fails
    "not running as the unprivileged user": "SANDBOX_USER",
    "unexpected environment variables": "SANDBOX_ENV",
    "the network is reachable": "SANDBOX_NETWORK",
    "the sandbox folder is writable": "SANDBOX_WRITABLE",
    "other processes may be visible": "SANDBOX_PROCESSES",
}
BOT = "github-actions[bot]"   # who GitHub names when one workflow starts another
HALT_TEXT = ("HALT IS SET (%s). Every run is now refused. %s To clear the halt, run the workflow "
             "owner-checks with the choice clear-halt.")
HALT_ADVICE = {
    "NON_OWNER_DISPATCH": "Someone other than the owner started a run: check who has access to this project first.",
    "LEDGER_INCONSISTENT": "The record does not add up: have the controller checked first.",
}


def env(name, default=""):
    return os.environ.get(name, default)


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def write_json(path, obj):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def read_limits(path):
    """limits.json, and the one piece of work whose job is in place beside it."""
    path = pathlib.Path(path)
    limits, card = read_json(path), path.parent / "job" / "job.json"
    if card.exists():
        limits["work"].setdefault(read_json(card)["work"], {"stage": "C", "allowed_sources": ["codex"]})
    return limits


def job_file(control, name):
    return read_json(pathlib.Path(control) / "job" / name)


def ready_made(control):
    return job_file(control, "expectations.json")["calibration"]


def b64e(data):
    return base64.b64encode(data).decode("ascii")


def b64d(text):
    return base64.b64decode(text.encode("ascii"), validate=True)


def out(name, value):
    """Hand one single-line value to the workflow (or print it when run by hand)."""
    value = str(value)
    if "\n" in value or "\r" in value:
        sys.exit("STOP: refusing to write a multi-line output")
    target = env("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8", newline="\n") as f:
            f.write("%s=%s\n" % (name, value))
    else:
        print("OUTPUT %s=%s" % (name, value))


def refuse(step, reasons):
    out("stop_reason", ",".join(reasons))
    print("STOP %s: %s" % (step, ", ".join(reasons)))
    sys.exit(2)


def clean_ids(values):
    """Only short fixed identifiers ever travel onward. Free text is dropped."""
    return sorted({v for v in values if isinstance(v, str) and ID_RE.match(v)}) if isinstance(values, list) else []


def plain(text, limit=300):
    """Free text written by an AI reaches the owner only as plain characters: no links, no markup."""
    if not isinstance(text, str):
        return ""
    return re.sub(r" +", " ", re.sub(r"[^A-Za-z0-9 _.,;:'()?!-]", " ", text))[:limit].strip()


def codes(text):
    """Reason codes written by this software."""
    return re.sub(r"[^A-Za-z0-9_,+ -]", "", text)[:300].strip()


def env_json(name):
    try:
        value = json.loads(b64d(env(name)))
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def part(obj, key):
    value = obj.get(key) if isinstance(obj, dict) else None
    return value if isinstance(value, dict) else {}


def halt_text(reason):
    return HALT_TEXT % (reason, HALT_ADVICE.get(reason, "Find out why before clearing it."))


def explain(reason):
    """Plain words for the reason codes this software wrote."""
    lines = []
    for code in [c for c in re.split(r"[ ,]+", reason) if c]:
        text = ai_io.say(code) or next((t for key, t in REASON_TEXT if code.startswith(key)), "")
        lines.append("- %s%s" % (code, (": " + text) if text else ""))
    return lines


def attempt_dir(ledger, work, attempt):
    return pathlib.Path(ledger) / "attempts" / work / str(int(attempt))


def describe(control, ids, work=""):
    """Plain words for clause, test and rule IDs, taken only from the fixed files."""
    control = pathlib.Path(control)
    text = dict(RULE_TEXT)
    if work.startswith("W-") and work != job_file(control, "job.json")["work"]:      # another job is in place: its clauses are not this work's
        return ["- %s: %s" % (i, text[i]) if i in text else "- " + i for i in ids]
    for line in (control / "job" / "objective.md").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^(C[0-9]+)\s+(.*)$", line)
        if m:
            text[m.group(1)] = m.group(2).strip()
    for test_id, spec in read_json(control / "job" / "expectations.json")["tests"].items():
        text[test_id] = spec["says"]
    return ["- %s: %s" % (i, text[i]) if i in text else "- " + i for i in ids]


def not_met(control, outcome, ids, work=""):
    return ["", "Tests in question:" if outcome in ("TEST_DISPUTE", "OBJECTIVE_UNCLEAR") else "Not met:"] + describe(control, ids, work) if ids else []


def same_run(ledger, work, run_id, attempt):
    """What earlier attempts in this same run came to."""
    found = [read_json(p) for p in sorted((pathlib.Path(ledger) / "attempts" / work).glob("*/outcome.json"))]
    return [o for o in found if str(o.get("run_id")) == str(run_id) and o.get("attempt") != attempt]


def notice(control, work, attempt, run_id, outcome, ids=(), detail="", halt="", cost=(), before=()):
    limits = read_json(pathlib.Path(control) / "limits.json")
    title = "[trial] run %s | %s attempt %s: %s" % (run_id, work, attempt or "-", "ACCEPTED" if outcome == "KEPT" else outcome)
    pack = work not in limits["work"]      # a job that came as a pack, not one of the fixed rehearsals
    counted = "Work %s, attempt %s of %s." % (work, attempt, limits["max_attempts"])
    if outcome == "NOT_STARTED":
        counted = "Work %s. Attempt %s was asked for. The limit is %s attempts." % (work, attempt, limits["max_attempts"])
        if not attempt:
            counted = "Work %s." % work
    if pack and work == job_file(control, "job.json")["work"]:
        counted += " The job: %s." % plain(job_file(control, "job.json").get("title"))
    lines = [PLAIN[outcome], "", counted]
    if outcome == "NOT_STARTED" and before:
        lines[0] = "NO SECOND ATTEMPT. The first attempt was refused, and the second did not begin. Nothing was accepted."
    lines += not_met(control, outcome, ids, work)
    if detail:
        lines += ["", detail]
    if outcome in WHO_DECIDES:
        lines += ["", WHO_DECIDES[outcome]]
    if outcome in RETRYABLE:
        more = str(attempt).isdigit() and int(attempt) < limits["max_attempts"]
        lines += ["", "One more attempt is allowed." + (" Once the reason above is dealt with, start the same job again with the same id." if pack else "") if more else
                  "The attempt limit is reached. No further attempt will be admitted for this piece of work."]
    for o in before:
        lines += ["", "THE ATTEMPT BEFORE IT, in this same run: " + PLAIN.get(o.get("outcome"), "")] + not_met(control, o.get("outcome"), o.get("diagnosis_ids", []), work)
    if halt:
        lines += ["", halt_text(halt)]
    if cost:
        lines += [""] + list(cost)
    return title, "\n".join(lines)


def write_evidence(adir):
    ev = adir / "evidence"
    ev.mkdir(parents=True, exist_ok=True)
    if env("O_REPLY_B64"):
        (ev / "reply.b64").write_text(env("O_REPLY_B64") + "\n", encoding="ascii", newline="\n")
    for name, var in (("candidate.py", "O_CANDIDATE_B64"), ("check.json", "O_CHECK_EVIDENCE_B64"),
                      ("review.json", "O_REVIEW_EVIDENCE_B64")):
        if env(var):
            try:
                (ev / name).write_bytes(b64d(env(var)))
            except ValueError:
                (ev / (name + ".undecodable")).write_text(env(var) + "\n", encoding="ascii", newline="\n")


# ---------------------------------------------------------------- what the AI calls cost

def worst_calls(limits, work, source):
    """Every call an attempt could make, at the most each could cost. Used when nothing better is known."""
    if limits["work"].get(work, {}).get("stage") == "A":
        return []              # stage A has no key, so it cannot call an AI
    return ([ai_io.most(limits, "builder")] if source == "codex" else []) + 2 * [ai_io.most(limits, "checker")]


def env_calls(name, unknown):
    """The calls another job reported, or the worst case if it reported nothing usable."""
    try:
        calls = json.loads(b64d(env(name)))
    except (ValueError, TypeError):
        return unknown
    return calls if ai_io.good_calls(calls) else unknown


def run_calls(limits, work, source, build, review):
    """The calls of this run, from the results of its two jobs that can call an AI."""
    calls = []
    if source == "codex" and build != "skipped":
        calls += env_calls("O_BUILD_CALLS_B64", [ai_io.most(limits, "builder")])
    if review != "skipped" and limits["work"].get(work, {}).get("stage") != "A":
        calls += env_calls("O_REVIEW_CALLS_B64", 2 * [ai_io.most(limits, "checker")])
    return calls


def ledger_calls(ledger, limits, leave_out=None, work_ids=None):
    """Every AI call in the record. An attempt that started and has no cost on record counts as the worst case."""
    led, calls = pathlib.Path(ledger), []
    for started in sorted(led.glob("attempts/*/*/started.json")):
        s, outcome = read_json(started), started.parent / "outcome.json"
        if started.parent == leave_out or (work_ids is not None and s.get("work") not in work_ids):
            continue
        known = read_json(outcome).get("calls") if outcome.exists() else None
        name = "run %s (%s, attempt %s)" % (s.get("run_id"), s.get("work"), s.get("attempt"))
        calls += [dict(c, run=name) for c in (known if ai_io.good_calls(known) else worst_calls(limits, s.get("work"), s.get("source")))]
    if work_ids is None:
        for path in sorted(led.glob("keychecks/*.json")):
            known = read_json(path).get("calls")
            calls += [dict(c, run="run %s (key check)" % path.stem) for c in (
                known if ai_io.good_calls(known) else [ai_io.most(limits, "key-openai"), ai_io.most(limits, "key-anthropic")])]
    return calls


def cost_note(ledger, limits, calls, leave_out=None, before=()):
    """before = earlier attempts in the same run: their calls are on record already, and belong to this run's cost."""
    first = [c for o in before for c in (o.get("calls") if ai_io.good_calls(o.get("calls")) else [])]
    return ai_io.cost_lines(first + calls, ledger_calls(ledger, limits, leave_out) + calls)


def keys_proved(ledger, sha):
    """Did the newest key check, at this same version, say that both keys and both models work?"""
    checks = [read_json(p) for p in pathlib.Path(ledger).glob("keychecks/*.json")]
    newest = max(checks, key=lambda c: (str(c.get("at")), int(c.get("run_id", 0))), default={})
    return newest.get("ok") is True and newest.get("controller_sha") == sha


def set_halt(ledger, reason, run_id):
    path = pathlib.Path(ledger) / "state" / "halt.json"
    if not path.exists():
        write_json(path, {"reason": reason, "run_id": str(run_id), "at": now()})


def started_by():
    """owner, rehearsal, or other. A rehearsal is started by the owner; its fixed software then
    starts the runs in the plan, and GitHub names those as started by its own robot. That is
    allowed only where the workflow file says so (G_REHEARSABLE), never for a real builder."""
    owner, names = env("G_OWNER"), {env("G_ACTOR"), env("G_TRIGGERING_ACTOR")}
    if owner and names == {owner}:
        return "owner"
    if names == {BOT} and env("G_REHEARSABLE") == "yes":
        return "rehearsal"
    return "other"


# ---------------------------------------------------------------- controls

def cmd_guard(a):
    reasons = []
    if env("G_EVENT") not in a.expect_event.split(","):
        reasons.append("WRONG_EVENT")
    if env("G_REF") != "refs/heads/main":
        reasons.append("NOT_MAIN")
    if env("G_RUN_ATTEMPT") != "1":
        reasons.append("RERUN_REFUSED")
    approved = env("G_APPROVED_SHA")
    if not SHA_RE.match(approved):
        reasons.append("PIN_MISSING")
    elif approved != env("G_SHA"):
        reasons.append("PIN_MISMATCH")
    if env("G_EVENT") == "workflow_dispatch" and started_by() == "other":
        reasons.append("NON_OWNER_DISPATCH")
    if reasons:
        refuse("guard", reasons)
    print("GUARD OK: started as expected, main branch, approved version, first run")


def cmd_controls(a):
    d = pathlib.Path(a.dir)
    reasons = []
    need = {"main": {"update", "deletion", "non_fast_forward"},
            "ledger": {"deletion", "non_fast_forward"},
            "new": {"creation"}}
    for branch in sorted(need):
        rules = read_json(d / ("rules-%s.json" % branch))
        have = {r.get("type") for r in rules if isinstance(r, dict)} if isinstance(rules, list) else set()
        missing = sorted(need[branch] - have)
        if missing:
            reasons.append("BRANCH_RULES_MISSING_%s_%s" % (branch.upper(), "+".join(missing)))
    if reasons:
        refuse("controls", reasons)
    print("CONTROLS OK: private project; main is locked; the record cannot be rewritten or "
          "deleted; new branches cannot be created")


def cmd_inputs(a):
    limits = read_limits(a.limits)
    work = limits["work"].get(a.work)
    reasons = []
    if work is None:
        reasons.append("UNKNOWN_WORK")
    elif a.source not in work["allowed_sources"]:
        reasons.append("SOURCE_NOT_ALLOWED")
    if reasons:
        refuse("inputs", reasons)
    print("INPUTS OK for %s from %s" % (a.work, a.source))


def manifest_of(root):
    root = pathlib.Path(root)
    files = [p for p in (root / "control").rglob("*") if p.is_file()]
    names = sorted(p.relative_to(root).as_posix() for p in files)
    listing = "".join("%s  %s\n" % (sha256_hex((root / n).read_bytes()), n) for n in names)
    return sha256_hex(listing.encode("utf-8"))


def cmd_manifest(a):
    print(manifest_of(a.root))


def cmd_install_check(a):
    want = read_json(a.limits)["branches"]
    have = {}
    for line in pathlib.Path(a.heads).read_text(encoding="utf-8").splitlines():
        cells = line.split()
        if len(cells) == 2 and cells[1].startswith("refs/heads/"):
            have[cells[1][len("refs/heads/"):]] = cells[0]
    # Key checks come before the first rehearsal, and each one adds one entry to the record. So the record
    # must begin with the reviewed commit, and nothing may have been done to it since except adding those.
    story = {"head": [], "root": [], "merge": [], "change": []}
    for line in pathlib.Path(a.story).read_text(encoding="utf-8").splitlines():
        kind, _, rest = line.partition(" ")
        story[kind].append(rest)
    problems = []
    if story["root"] != [want["ledger"]] or story["head"] != [have.get("ledger")] or story["merge"]:
        problems.append("BRANCH_NOT_AS_REVIEWED_LEDGER")
    if not all(re.fullmatch(r"A\tkeychecks/[0-9]{1,20}\.json", c) for c in story["change"]):
        problems.append("RECORD_ALREADY_USED")
    problems += ["UNEXPECTED_BRANCH_" + re.sub(r"[^A-Za-z0-9_-]", "?", name)
                 for name in sorted(set(have) - set(want) - {"main"})]
    if have.get("main") != env("G_SHA"):
        problems.append("MAIN_MOVED")
    if problems:
        refuse("install-check", problems)
    print("INSTALL OK: main is the version of this run, and the record begins with its reviewed first commit, "
          "and since then holds only key checks (%d)" % len(story["change"]))


# ---------------------------------------------------------------- job packs, and the exchange

def one_of_each(pairs):
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("the same name twice")
    return dict(pairs)


def read_pack(data, pack_id, limits):
    """(reason or "", {file name: text}). limits must be the file as it is, without the work of any pack."""
    if sha256_hex(data) != pack_id:
        return "PACK_CHANGED", {}
    try:
        pack = json.loads(data.decode("ascii"), object_pairs_hook=one_of_each)
        files = pack["files"]
        ok = (len(data) <= limits["pack_max_bytes"] and set(pack) == {"form", "files"} and pack["form"] == 1 and PACK_FILES <= set(files)
              and all(isinstance(t, str) and t.isascii() and "\r" not in t for t in files.values())
              and all(n in PACK_FILES or re.fullmatch(r"fixtures/[a-z0-9_]{1,60}\.py", n) for n in files))
        card, allowed = json.loads(files["job.json"]), json.loads(files["allowed.json"])
        ready = json.loads(files["expectations.json"])["calibration"]
        ok = (ok and re.fullmatch(r"W-[0-9]{4}", card["work"]) and card["work"] not in limits["work"]
              and re.fullmatch(r"[a-z][a-z_]{0,40}\.py", allowed["path"])
              and {"fixtures/" + r["file"] for r in ready.values()} == set(files) - PACK_FILES
              and any(r["must_fail"] == [] for r in ready.values()) and any(r["must_fail"] for r in ready.values())
              and all(re.fullmatch(r"[a-z0-9-]{1,60}", n) for n in ready))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        ok = False
    return ("", files) if ok else ("PACK_NOT_USABLE", {})


def cmd_pack_check(a):
    path, pack_id = pathlib.Path(a.file), env("PACK").strip().lower()
    if not PACK_RE.match(pack_id):
        refuse("pack-check", ["PACK_ID_BAD"])
    if not path.exists():
        refuse("pack-check", ["PACK_NOT_FOUND"])
    data = path.read_bytes()
    why, files = read_pack(data, pack_id, read_json(a.limits))
    if why:
        refuse("pack-check", [why])
    out("pack_id", pack_id)
    out("work", json.loads(files["job.json"])["work"])
    out("pack_b64", b64e(zlib.compress(data, 9)))
    print("PACK OK: %s, %d files, exactly the one the id stands for" % (json.loads(files["job.json"])["work"], len(files)))


def cmd_place_pack(a):
    control = pathlib.Path(a.control)
    limits = read_json(control / "limits.json")
    try:
        data = zlib.decompressobj().decompress(b64d(env("PACK_B64")), limits["pack_max_bytes"] + 1)
    except (ValueError, zlib.error):
        data = b""
    why, files = read_pack(data, env("PACK"), limits)
    if why:
        sys.exit("STOP place-pack: " + why)
    shutil.rmtree(control / "job")
    for name, text in files.items():
        target = control / "job" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("ascii"))
    print("job pack in place: %d files" % len(files))


def cmd_handover(a):
    """Only copies. The file is taken again from the record and must still have the fingerprint it was accepted with."""
    led, target = pathlib.Path(a.ledger), pathlib.Path(a.out) / "results" / a.work
    if not re.fullmatch(r"W-[0-9]{4}", a.work) or not RUN_RE.match(a.run_id):
        sys.exit("STOP handover: BAD_INPUT")
    acc, said = led / "accepted" / a.work, {"work": a.work, "run_id": a.run_id, "accepted": False}
    if acc.exists():
        record = read_json(acc / "record.json")
        if sha256_hex((acc / record["file"]).read_bytes()) != record["file_sha256"]:
            sys.exit("STOP handover: the file on record is not the file that was accepted")
        said.update(accepted=True, file=record["file"], file_sha256=record["file_sha256"], pack=record["pack"], controller_sha=record["controller_sha"])
    if target.is_symlink() or target.parent.is_symlink():
        sys.exit("STOP handover: BAD_INPUT")
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    for kind in ("attempts", "accepted"):
        if (led / kind / a.work).exists():
            shutil.copytree(led / kind / a.work, target / kind)
    refusals = [p for p in sorted(led.glob("refusals/*.json")) if read_json(p).get("work") == a.work]
    for p in refusals:
        (target / "refusals").mkdir(exist_ok=True)
        shutil.copyfile(p, target / "refusals" / p.name)
    write_json(target / "summary.json", said)
    print("handover ready: " + (said["file_sha256"] if said["accepted"] else "nothing accepted"))


# ---------------------------------------------------------------- builder side

def cmd_fixture_reply(a):
    text = (pathlib.Path(a.control) / "job" / "fixtures" / ready_made(a.control)[a.source]["file"]).read_text(encoding="ascii")
    print(json.dumps({"nonce": a.nonce, "path": job_file(a.control, "allowed.json")["path"], "content": text,
                      "untested": "Rehearsal fixture. Not produced by a builder."}))


def tell_builder(previous, fb):
    """Why the attempt before this one failed, in plain words. Built only from fixed texts, clause and rule numbers and
    the kind of failure. Never a test, a test's number, an input a test uses, or anything an AI wrote."""
    lines = [{"REFUSED_VALIDATION": "Your previous file was refused before it was run, because it broke these file rules:",
              "REFUSED_TESTS": "Your previous file was run, and it did not do what these clauses of the objective ask:",
              "REFUSED_REVIEW": "Your previous file passed the fixed tests, but the checker who read it found that it does not meet these clauses for every input:",
              }.get(previous, "The previous attempt gave no result. That was not the fault of a file.")]
    how = part(fb, "how")
    for i in [i for i in clean_ids(fb.get("ids", [])) if i[0] in "CV"]:
        kinds = [codes(k) for k in how.get(i, []) if isinstance(k, str)] if isinstance(how.get(i), list) else []
        lines.append("- %s%s" % (i, ": " + (RULE_TEXT.get(i) or " and ".join(kinds)) if i in RULE_TEXT or kinds else ""))
    ended = {"TIMEOUT": "It took too long and was stopped.", "LOAD": "It could not be loaded.", "CRASH": "It stopped the test run part-way."}.get(fb.get("fault"))
    return lines + ([ended] if ended else []) + ["Write the whole file again, so that it meets every clause and every rule."]


def constants_text(allowed):
    if "text_constants" in allowed:
        return ("- Constants: True, False and None; these whole numbers only: %s; and these texts only, each exactly as written here: %s"
                % (", ".join(map(str, allowed["number_constants"])), ", ".join(json.dumps(t) for t in allowed["text_constants"])))
    return ("- Constants: text, whole numbers, decimal numbers, True, False, None. A text constant is at most %d characters and uses only these "
            "characters (the space is allowed): %s" % (allowed["max_string_constant"], allowed["string_characters"]))


def cmd_codex_prompt(a):
    control = pathlib.Path(a.control)
    allowed = read_json(control / "job" / "allowed.json")
    limits = read_json(control / "limits.json")
    try:
        fb = json.loads(a.feedback) if a.feedback else {}
    except ValueError:
        fb = {}
    previous = fb.get("previous_outcome", "") if isinstance(fb, dict) else ""
    if previous in RETRYABLE:
        feedback = "\n".join(tell_builder(previous, fb))
    else:
        feedback = "This is the first attempt. There is no feedback."
    text = (control / "prompts" / "codex_assignment.md").read_text(encoding="utf-8")
    values = {
        "WORK": a.work, "ATTEMPT": str(int(a.attempt)), "MAX_ATTEMPTS": str(limits["max_attempts"]),
        "NONCE": a.nonce,
        "OBJECTIVE": (control / "job" / "objective.md").read_text(encoding="utf-8").strip(),
        "BUILTINS": ", ".join(allowed["builtins"]), "METHODS": ", ".join(allowed["methods"]),
        "PATH": allowed["path"], "CONSTANTS": constants_text(allowed),
        "FUNCTIONS": "\n".join("    %s(%s)" % (n, ", ".join(p)) for n, p in allowed["functions"].items()),
        "MAX_LINES": str(limits["candidate_max_lines"]), "MAX_BYTES": str(limits["candidate_max_bytes"]),
        "FEEDBACK": feedback,
    }
    for key, value in values.items():
        text = text.replace("{{%s}}" % key, value)
    if "{{" in text:
        sys.exit("STOP codex-prompt: an unfilled placeholder remains")
    if len(text.encode("utf-8")) > limits["builder"]["prompt_max_bytes"]:
        sys.exit("STOP codex-prompt: the assignment is too long")
    sys.stdout.write(text)


def cmd_pack_reply(a):
    limit = read_json(a.limits)["reply_max_bytes"]
    data = pathlib.Path(a.reply).read_bytes()[:limit + 1]   # one byte over the limit is enough to be refused as V01
    out("reply_b64", b64e(data))
    print("reply packed: %d bytes" % len(data))


# ---------------------------------------------------------------- checks

def cmd_tests_verdict(a):
    exp = read_json(a.expectations)
    order = list(exp["tests"])
    text = pathlib.Path(a.out).read_text(encoding="utf-8", errors="replace")
    prefix = a.marker + " "
    lines = [l[len(prefix):] for l in text.splitlines() if l.startswith(prefix)]
    code = int(a.exit_code)
    complete = code == 0 and len(lines) == len(order) + 1 and lines[-1] == "DONE %d" % len(order)
    results = {}
    for i, t in enumerate(order):
        got = lines[i] if i < len(lines) else ""
        if got == t + " PASS":
            results[t] = "PASS"
        elif got.startswith(t + " FAIL:"):
            kind = got[len(t) + 6:]
            results[t] = "FAIL:" + (kind if re.fullmatch(r"[A-Za-z]{1,40}", kind) else "Other")
        else:
            results[t] = "NO_RESULT"
            complete = False
    failed = [t for t in order if results[t] != "PASS"]
    fault = ""
    if not complete:
        fault = ("TIMEOUT" if code in (124, 137)
                 else "LOAD" if any(l.startswith("LOAD FAIL") for l in lines) else "CRASH")
    print(json.dumps({
        "passed": complete and not failed,
        "complete": complete,
        "fault": fault,
        "results": results,
        "failed": failed,
        "clauses_failed": sorted({c for t in failed for c in exp["tests"][t]["clauses"]}),
        "candidate_sha256": sha256_hex(pathlib.Path(a.candidate).read_bytes()),
        "sandbox_exit_code": code,
    }, indent=1, sort_keys=True))


def cmd_calibration_verdict(a):
    exp = read_json(pathlib.Path(a.control) / "job" / "expectations.json")
    d = pathlib.Path(a.dir)
    v = read_json(d / "validate.json")
    if v["status"] != "CANDIDATE":
        sys.exit("STOP calibration: the validator refused %s (%s)" % (a.source, ",".join(v["rules_failed"])))
    t = read_json(d / "tests.json")
    must = exp["calibration"][a.source]["must_fail"]
    if t["fault"] or sorted(t["failed"]) != sorted(must):
        sys.exit("STOP calibration: %s should fail exactly %s but failed %s %s"
                 % (a.source, must, t["failed"], t["fault"]))
    print("calibration %s: as expected (fails %s)" % (a.source, ", ".join(must) if must else "nothing"))


def cmd_calibration_names(a):
    print("\n".join(ready_made(a.control)))


def cmd_calibration_reason(a):
    if a.source in ready_made(a.control):      # the sandbox was proved, so a ready-made file gave the wrong result
        refuse("calibration", ["CALIBRATION_WRONG_" + a.source])
    path = pathlib.Path(a.dir) / "probe.out"
    text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    found = []
    for line in text.splitlines():
        if line.startswith("PROBE FAILED: "):
            for problem in line[len("PROBE FAILED: "):].split("; "):
                folder = re.fullmatch(r"/([a-z/]{1,20}) is not empty", problem)
                found.append("SANDBOX_NOT_EMPTY_" + folder.group(1).replace("/", "-") if folder
                             else PROBE_CODES.get(problem, "SANDBOX_NOT_PROVED"))
    refuse("calibration", found or ["SANDBOX_NOT_PROVED"])


def cmd_check_outputs(a):
    d = pathlib.Path(a.dir)
    v = read_json(d / "validate.json")
    evidence = {"validate": v}
    if v["status"] == "CANDIDATE":
        t = read_json(d / "tests.json")
        evidence["tests"] = t
        data = (d / "candidate.py").read_bytes()
        if sha256_hex(data) != v["canonical_sha256"] or t["candidate_sha256"] != v["canonical_sha256"]:
            sys.exit("STOP check: the validated file and the tested file are not the same file")
        status = "CANDIDATE_PASSED" if t["passed"] is True else "CANDIDATE_FAILED"
        out("candidate_b64", b64e(data))
        out("candidate_sha256", v["canonical_sha256"])
    elif v["status"] in ("REFUSED", "STOP"):
        status = v["status"]
    else:
        sys.exit("STOP check: unknown validator status")
    out("evidence_b64", b64e(json.dumps(evidence, sort_keys=True).encode("utf-8")))
    out("status", status)
    print("check: " + status)


# ---------------------------------------------------------------- ledger

def diag_key(outcome):
    return (outcome.get("outcome"), tuple(outcome.get("diagnosis_ids", [])))


def cmd_admit(a):
    led = pathlib.Path(a.ledger)
    limits = read_limits(a.limits)
    pack = env("PACK")

    def stop(reason, detail=""):
        out("refusal", reason)
        print("STOP admit: %s%s" % (reason, (" (" + detail + ")") if detail else ""))
        sys.exit(2)

    halt = led / "state" / "halt.json"
    if halt.exists():
        stop("HALT_IS_SET", codes(str(read_json(halt).get("reason"))))
    work = limits["work"].get(a.work)
    if work is None:
        stop("UNKNOWN_WORK")
    if a.source not in work["allowed_sources"]:
        stop("SOURCE_NOT_ALLOWED", "%s may only use %s" % (a.work, ", ".join(work["allowed_sources"])))
    if (not re.fullmatch(r"[0-9]{1,3}|next", a.attempt) or not SHA_RE.match(a.sha)
            or not re.fullmatch(r"[0-9a-f]{64}", a.manifest) or not RUN_RE.match(a.run_id)
            or not re.fullmatch(r"([0-9a-f]{64})?", pack)):
        stop("BAD_INPUT")
    if (led / "accepted" / a.work).exists():
        stop("ALREADY_ACCEPTED", "this piece of work has been accepted once and cannot be accepted again")
    wdir = led / "attempts" / a.work
    used = sorted(int(p.name) for p in wdir.iterdir() if p.is_dir() and p.name.isdigit()) if wdir.exists() else []
    if used != list(range(1, len(used) + 1)):
        stop("LEDGER_INCONSISTENT")
    if any(read_json(wdir / str(u) / "started.json").get("pack", "") != pack for u in used):
        stop("PACK_DIFFERENT")
    n = len(used) + 1 if a.attempt == "next" else int(a.attempt)
    if n != len(used) + 1:
        stop("ATTEMPT_NOT_NEXT", "the next unused attempt is %d" % (len(used) + 1))
    if n > limits["max_attempts"]:
        stop("ATTEMPT_LIMIT", "the limit is %d" % limits["max_attempts"])
    if work["stage"] in ("B", "C") and not keys_proved(led, a.sha):
        stop("KEY_CHECK_NEEDED")
    if a.source == "codex":
        so_far = ai_io.add_up(ledger_calls(led, limits))["openai"][0]
        one_more = ai_io.most(limits, "builder")["micro_usd"]
        if so_far + one_more > limits["openai_total_limit_usd"] * 1000000:
            stop("OPENAI_TOTAL_TOO_HIGH", "%s so far, %s for one more, limit $%d" % (
                ai_io.dollars(so_far), ai_io.dollars(one_more), limits["openai_total_limit_usd"]))
    feedback = {}
    if n > 1:
        prev = wdir / str(n - 1) / "outcome.json"
        if not prev.exists():
            stop("PREVIOUS_ATTEMPT_NOT_CLOSED")
        o = read_json(prev)
        if o.get("outcome") not in RETRYABLE:
            stop("NOT_RETRYABLE", "the previous attempt ended as %s" % codes(str(o.get("outcome"))))
        if n > 2 and diag_key(o) == diag_key(read_json(wdir / str(n - 2) / "outcome.json")):
            stop("NO_NEW_DIAGNOSIS", "the last two attempts failed in the same way")
        feedback = {"previous_outcome": o["outcome"], "ids": clean_ids(o.get("diagnosis_ids", []))}
        feedback.update({k: o[k] for k in ("how", "fault") if o.get(k)})
    nonce = secrets.token_hex(16)
    write_json(wdir / str(n) / "started.json", {
        "work": a.work, "attempt": n, "source": a.source, "run_id": a.run_id, "pack": pack,
        "controller_sha": a.sha, "manifest_sha256": a.manifest, "nonce": nonce, "started_by": started_by(),
        "started_at": now()})
    out("nonce", nonce)
    out("attempt", n)
    out("feedback", json.dumps(feedback, sort_keys=True, separators=(",", ":")))
    print("ADMITTED %s attempt %d of %d" % (a.work, n, limits["max_attempts"]))


def cmd_keep(a):
    led = pathlib.Path(a.ledger)
    control = pathlib.Path(a.control)
    limits = read_limits(control / "limits.json")
    tests = sorted(read_json(control / "job" / "expectations.json")["tests"])
    if a.work not in limits["work"] or not a.attempt.isdigit() or not RUN_RE.match(a.run_id):
        sys.exit("STOP keep: BAD_INPUT")
    adir = attempt_dir(led, a.work, a.attempt)
    problems = []
    try:
        started = read_json(adir / "started.json")
        data = b64d(env("O_CANDIDATE_B64"))
        sha = sha256_hex(data)
        check, review = env_json("O_CHECK_EVIDENCE_B64"), env_json("O_REVIEW_EVIDENCE_B64")
        v, t = part(check, "validate"), part(check, "tests")
        c1, c2 = part(review, "call1"), part(review, "call2")
        results = t.get("results") if isinstance(t.get("results"), dict) else {}
        model = limits["review"]["model"]
        facts = {
            "RUN": str(started.get("run_id")) == a.run_id,
            "VERSION": started.get("controller_sha") == a.sha
                       and started.get("manifest_sha256") == a.manifest == manifest_of(control.parent),
            "PACK": started.get("pack", "") == env("PACK"),
            "NONCE": bool(started.get("nonce")) and started.get("nonce") == env("O_NONCE"),
            "NOT_CLOSED": not (adir / "outcome.json").exists(),
            "NOT_ACCEPTED_BEFORE": not (led / "accepted" / a.work).exists(),
            "FILE_HASH": bool(data) and sha == env("O_CANDIDATE_SHA256"),
            "VALIDATED": v.get("status") == "CANDIDATE" and v.get("canonical_sha256") == sha
                         and v.get("nonce") == started.get("nonce"),
            "TESTED": t.get("passed") is True and t.get("complete") is True and t.get("candidate_sha256") == sha
                      and sorted(results) == tests and all(r == "PASS" for r in results.values()),
            "REVIEWED": c1.get("agree") is True and c1.get("model") == model and c2.get("model") == model
                        and c2.get("verdict") == "PASS" and c2.get("failed_clauses") == []
                        and c2.get("disputed_tests") == [] and c2.get("candidate_sha256") == sha
                        and c2.get("nonce") == started.get("nonce") and c2.get("manifest_sha256") == a.manifest,
            "STATUS": env("O_CHECK_STATUS") == "CANDIDATE_PASSED" and env("O_VERDICT") == "PASS",
        }
        problems = [name for name, ok in facts.items() if not ok]
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        problems = ["UNREADABLE_EVIDENCE_" + type(exc).__name__]
    if problems:
        print("STOP keep: " + ", ".join(problems))
        sys.exit(2)
    write_evidence(adir)
    acc = led / "accepted" / a.work
    acc.mkdir(parents=True)
    name = job_file(control, "allowed.json")["path"]
    (acc / name).write_bytes(data)
    write_json(acc / "record.json", {
        "work": a.work, "attempt": int(a.attempt), "run_id": a.run_id, "file": name, "file_sha256": sha, "pack": env("PACK"),
        "controller_sha": a.sha, "manifest_sha256": a.manifest, "nonce": started["nonce"],
        "tests_passed": tests, "review_model": model,
        "review_message_ids": [c1.get("message_id"), c2.get("message_id")],
        "builder_said_untested": plain(v.get("untested"), 500), "accepted_at": now()})
    untested = plain(v.get("untested"))
    calls = run_calls(limits, a.work, started.get("source"), "success", "success")
    before = same_run(led, a.work, a.run_id, int(a.attempt))
    title, body = notice(control, a.work, int(a.attempt), a.run_id, "KEPT", detail="The file is %s. Its fingerprint is %s." % (name, sha) + (
        "\n\nThe builder declared this as untested (not verified): " + untested if untested else ""),
        cost=cost_note(led, limits, calls, adir, before), before=before)
    write_json(adir / "outcome.json", {
        "work": a.work, "attempt": int(a.attempt), "run_id": a.run_id, "outcome": "KEPT",
        "stage": "keep", "retryable": False, "diagnosis_ids": [], "detail": "", "file_sha256": sha, "calls": calls,
        "started_by": started.get("started_by"), "closed_at": now(), "notice_title": title, "notice_body": body})
    print("KEPT %s attempt %s file %s" % (a.work, a.attempt, sha))


def classify(r, control):
    """An admitted attempt that was not kept: say how it ended. Never returns KEPT."""
    def ended(job, error):
        return error if r[job] == "failure" else "INCOMPLETE"

    def why(name):
        reason = codes(env(name))
        return ("Reason:\n" + "\n".join(explain(reason))) if reason else \
            "Reason: not reported. The step was cut short, or failed before it could call the AI. The run log has its last lines."
    if r["build"] != "success":
        return ended("build", "BUILD_ERROR"), "build", [], why("O_BUILD_REASON")
    if r["check"] != "success":
        return ended("check", "CONTROLLER_FAULT"), "check", [], "The check job did not finish."
    status = env("O_CHECK_STATUS")
    check = env_json("O_CHECK_EVIDENCE_B64")
    v, t = part(check, "validate"), part(check, "tests")
    if status == "REFUSED":
        return "REFUSED_VALIDATION", "check", clean_ids(v.get("rules_failed", [])), ""
    if status == "STOP":
        kind = "BUILDER_STOPPED" if v.get("kind") == "OBJECTIVE_UNCLEAR" else "BUILDER_BLOCKED"
        return kind, "check", [], "The builder wrote (not verified): " + plain(v.get("stop"))
    if status == "CANDIDATE_FAILED":
        fault = t.get("fault") if t.get("fault") in ("TIMEOUT", "LOAD", "CRASH") else ""
        detail = "Failed tests: " + ", ".join(clean_ids(t.get("failed", []))) + "."
        if fault:
            detail += " The test run ended early (%s)." % fault
        return "REFUSED_TESTS", "check", clean_ids(t.get("clauses_failed", [])), detail
    if status != "CANDIDATE_PASSED":
        return "CONTROLLER_FAULT", "check", [], "The check job gave no status."
    if r["review"] != "success":
        return ended("review", "REVIEW_ERROR"), "review", [], why("O_REVIEW_REASON")
    verdict = env("O_VERDICT")
    review = env_json("O_REVIEW_EVIDENCE_B64")
    c1, c2 = part(review, "call1"), part(review, "call2")
    said = plain(c2.get("notes"))
    said = ("The checker wrote (not verified): " + said) if said else ""
    if verdict == "FAIL":
        return "REFUSED_REVIEW", "review", clean_ids(c2.get("failed_clauses", [])), said
    if verdict == "TEST_DISPUTE":
        qs = read_json(pathlib.Path(control) / "job" / "expectations.json")["review_call1"]
        unclear = [q for q in clean_ids(c1.get("unclear", [])) if q in qs]
        differ = [q for q in clean_ids(c1.get("mismatches", [])) if q in qs and q not in unclear]
        read = ["- %s %s The tests expect %s. The checker reads %s." % (
            q, qs[q]["text"], qs[q]["expected"], codes(str(part(c1, "answers").get(q)))) for q in differ]
        if unclear:
            detail = "The objective does not say:\n" + "\n".join("- %s %s" % (q, qs[q]["text"]) for q in unclear)
            if read:
                detail += "\n\nAlso read differently (for the evaluator, not for you):\n" + "\n".join(read)
            return "OBJECTIVE_UNCLEAR", "review", sorted({t for q in unclear for t in qs[q]["tests"]}), detail
        detail = ("Both versions:\n" + "\n".join(read)) if read else said
        return "TEST_DISPUTE", "review", clean_ids(review.get("disputed_tests", [])), detail
    if verdict != "PASS":
        return "CONTROLLER_FAULT", "review", [], "The review job gave no verdict."
    return ended("keep", "CONTROLLER_FAULT"), "keep", [], "Every check passed but the result could not be recorded."


def how_it_failed(control, t):
    """For the builder: which clause went wrong, and in which way. No test is named."""
    tests, results, how = job_file(control, "expectations.json")["tests"], part(t, "results"), {}
    for i in clean_ids(t.get("failed", [])):
        said = str(results.get(i))
        kind = "a wrong reply" if said == "FAIL:AssertionError" else "it stopped with " + codes(said[5:]) if said.startswith("FAIL:") else ""
        for clause in part(tests, i).get("clauses", []) if kind else []:
            how[clause] = sorted(set(how.get(clause, []) + [kind]))
    return how


def cmd_close(a):
    led = pathlib.Path(a.ledger)
    control = pathlib.Path(a.control)
    limits = read_limits(control / "limits.json")
    if not RUN_RE.match(a.run_id):
        sys.exit("STOP close: BAD_INPUT")
    if env("G_RUN_ATTEMPT") != "1":
        out("outcome", "RERUN_REFUSED")
        print("re-run refused: nothing is recorded twice")
        return
    r = {job: env("R_" + job.upper()) for job in JOBS}
    known = a.work in limits["work"]
    work = a.work if known else "UNKNOWN"
    source = a.source if a.source in ready_made(control) or a.source == "codex" else "UNKNOWN"
    if a.attempt == "next":       # the one this run started last, if it started any that this job must close
        mine_open = [n for w, n, run in open_attempts(led) if w == work and str(run) == a.run_id]
        kept = [o["attempt"] for o in same_run(led, work, a.run_id, 0) if o.get("outcome") == "KEPT"]
        a.attempt = str((mine_open + kept + [0])[0])
    attempt = int(a.attempt) if a.attempt.isdigit() and len(a.attempt) <= 3 else 0
    before = same_run(led, work, a.run_id, attempt)
    adir = led / "attempts" / work / str(attempt)
    halt = "NON_OWNER_DISPATCH" if env("G_EVENT") == "workflow_dispatch" and started_by() == "other" else ""
    started = adir / "started.json"
    mine = known and started.exists() and str(read_json(started).get("run_id")) == a.run_id
    existing = read_json(adir / "outcome.json") if mine and (adir / "outcome.json").exists() else None
    if not mine:
        outcome = "NOT_STARTED"
        if r["admit"] == "success":
            halt = halt or "LEDGER_INCONSISTENT"
        reason = codes((env("O_STOP_REASON") + " " + env("O_ADMIT_REFUSAL")).strip())
        detail = ("Reason:\n" + "\n".join(explain(reason))) if reason else \
            "Reason: not reported. The run log has a line that starts STOP."
        title, body = notice(control, work, attempt, a.run_id, outcome, detail=detail, halt=halt,
                             cost=cost_note(led, limits, [], None, before), before=before)
        write_json(led / "refusals" / ("%s.json" % a.run_id), {
            "work": work, "attempt": attempt, "source": source, "run_id": a.run_id, "reason": reason,
            "job_results": r, "started_by": started_by(), "at": now(), "notice_title": title, "notice_body": body})
    elif existing is not None and existing.get("outcome") == "KEPT":
        outcome, title = "KEPT", existing["notice_title"]
        body = existing["notice_body"] + (("\n\n" + halt_text(halt)) if halt else "")
    elif existing is not None:
        outcome, halt = "CONTROLLER_FAULT", halt or "LEDGER_INCONSISTENT"
        title, body = notice(control, work, attempt, a.run_id, outcome,
                             detail="An outcome was already recorded for this attempt.", halt=halt)
    else:
        outcome, stage, ids, detail = classify(r, control)
        calls = run_calls(limits, work, source, r["build"], r["review"])
        title, body = notice(control, work, attempt, a.run_id, outcome, ids=ids, detail=detail, halt=halt,
                             cost=cost_note(led, limits, calls, adir, before), before=before)
        write_evidence(adir)
        t = part(env_json("O_CHECK_EVIDENCE_B64"), "tests") if outcome == "REFUSED_TESTS" else {}
        write_json(adir / "outcome.json", {
            "work": work, "attempt": attempt, "run_id": a.run_id, "outcome": outcome,
            "stage": stage, "retryable": outcome in RETRYABLE, "diagnosis_ids": ids, "detail": detail, "calls": calls,
            "how": how_it_failed(control, t), "fault": codes(str(t.get("fault") or "")), "job_results": r, "started_by": read_json(started).get("started_by"), "closed_at": now(), "notice_title": title, "notice_body": body})
    if halt:
        set_halt(led, halt, a.run_id)
    # A second attempt follows by itself only when the file was at fault. After a fault of a service, a key or a cancel, the owner decides.
    out("again", "yes" if mine and existing is None and outcome in JUDGED and attempt < limits["max_attempts"] and not halt else "no")
    out("outcome", outcome)
    out("notice_title", title)
    out("notice_body_b64", b64e(body.encode("utf-8")))
    print("CLOSED %s attempt %s: %s" % (work, attempt, outcome))


def open_attempts(led):
    found = []
    for started in sorted(pathlib.Path(led).glob("attempts/*/*/started.json")):
        if not (started.parent / "outcome.json").exists():
            s = read_json(started)
            found.append((s["work"], s["attempt"], s["run_id"]))
    return found


def cmd_open_attempts(a):
    for work, attempt, run_id in open_attempts(a.ledger):
        print("%s %s %s" % (work, attempt, run_id))


def cmd_vanish(a):
    if a.run_status not in ("completed", "not_found"):
        print("run still active or unknown (%s): left alone" % codes(a.run_status))
        return
    adir = attempt_dir(a.ledger, a.work, a.attempt)
    if not (adir / "started.json").exists() or (adir / "outcome.json").exists():
        print("nothing to close")
        return
    started = read_json(adir / "started.json")
    run_id = str(started["run_id"])
    limits = read_limits(pathlib.Path(a.control) / "limits.json")
    before = same_run(a.ledger, a.work, run_id, int(a.attempt))
    calls = worst_calls(limits, a.work, started.get("source"))
    title, body = notice(a.control, a.work, int(a.attempt), run_id, "VANISHED",
                         cost=cost_note(a.ledger, limits, calls, adir, before), before=before)
    write_json(adir / "outcome.json", {
        "work": a.work, "attempt": int(a.attempt), "run_id": run_id, "outcome": "VANISHED",
        "stage": "unknown", "retryable": True, "diagnosis_ids": [], "detail": "", "calls": calls,
        "started_by": started.get("started_by"), "closed_at": now(), "notice_title": title, "notice_body": body})
    print("VANISHED %s attempt %s run %s" % (a.work, a.attempt, run_id))


def cmd_notices(a):
    led = pathlib.Path(a.ledger)
    oldest, found = time.time() - 3600 * int(a.max_age_hours), {}      # one notice for each run: that of its last attempt
    for path in sorted(list(led.glob("attempts/*/*/outcome.json")) + list(led.glob("refusals/*.json"))):
        o = read_json(path)
        if o.get("started_by") == "rehearsal":
            continue   # the rehearsal gives one notice for all its runs
        try:
            when = calendar.timegm(time.strptime(o.get("closed_at") or o.get("at"), "%Y-%m-%dT%H:%M:%SZ"))
        except (TypeError, ValueError):
            continue
        if when >= oldest and o.get("notice_title") and o.get("notice_body") and RUN_RE.match(str(o.get("run_id"))):
            found[str(o["run_id"])] = "%s\t%s\t%s" % (o["run_id"], o["notice_title"], b64e(o["notice_body"].encode("utf-8")))
    for line in found.values():
        print(line)


def cmd_key_record(a):
    """Written by a job that holds no key, from what the two key steps reported. It counts no attempt."""
    led, limits = pathlib.Path(a.ledger), read_json(a.limits)
    if not RUN_RE.match(a.run_id) or not SHA_RE.match(a.sha):
        sys.exit("STOP key-record: BAD_INPUT")
    calls, reasons = [], []
    for service in ("openai", "anthropic"):
        up = service.upper()
        reason = codes(env("O_%s_REASON" % up))
        if env("R_" + up) != "success" or reason:
            reasons.append(reason or up + "_NOT_FINISHED")
        if env("R_" + up) != "skipped":
            calls += env_calls("O_%s_CALLS_B64" % up, [ai_io.most(limits, "key-" + service)])
    path = led / "keychecks" / (a.run_id + ".json")
    if path.exists():
        sys.exit("STOP key-record: this run is already on record")
    cost = cost_note(led, limits, calls)
    write_json(path, {"run_id": a.run_id, "controller_sha": a.sha, "ok": not reasons, "reason": ",".join(reasons),
                      "calls": calls, "at": now()})
    if reasons:
        head = ["THE KEY CHECK DID NOT PASS. Nothing was counted, so no attempt is lost.", "", "Reason:"] + explain(",".join(reasons))
        head += ["", "The other key works." if len(reasons) == 1 else "Neither key has been shown to work.", "",
                 "Stop here and show this to the AI Chief of Staff evaluator."]
    else:
        head = ["BOTH KEYS WORK. Each key was accepted, and each exact model answered (%s and %s). No attempt was counted."
                % (limits["builder"]["model"], limits["review"]["model"])]
    out("title", "[trial] run %s | key check: %s" % (a.run_id, "BOTH KEYS WORK" if not reasons else "DID NOT PASS"))
    out("body_b64", b64e("\n".join(head + [""] + cost).encode("utf-8")))
    out("ok", "no" if reasons else "yes")
    print("key check: " + (", ".join(reasons) or "both keys work"))


def cmd_recorded_runs(a):
    led = pathlib.Path(a.ledger)
    paths = (list(led.glob("attempts/*/*/started.json")) + list(led.glob("attempts/*/*/outcome.json"))
             + list(led.glob("keychecks/*.json")) + list(led.glob("refusals/*.json")))
    for run_id in sorted({str(read_json(p).get("run_id")) for p in paths}):
        if RUN_RE.match(run_id):
            print(run_id)



# ---------------------------------------------------------------- rehearsal and overdue

def plan_steps(a):
    return read_json(pathlib.Path(a.control) / "job" / "rehearsal.json")[a.stage]


def cmd_rehearsal_steps(a):
    for n, s in enumerate(plan_steps(a), 1):
        print("%d\t%s\t%s\t%s\t%s" % (n, s["do"], s.get("workflow", "-"), s.get("of", "-"),
                                      json.dumps(s.get("inputs", {}), sort_keys=True, separators=(",", ":"))))


def cmd_rehearsal_judge(a):
    s = plan_steps(a)[int(a.step) - 1]
    led, want, work = pathlib.Path(a.ledger), s["want"], s.get("inputs", {}).get("work_id")
    problems, said = [], ""
    if "conclusion" in want and a.conclusion != want["conclusion"]:
        problems.append("the run ended as " + codes(a.conclusion))
    if want.get("unchanged") and (not a.before or a.before != a.after):
        problems.append("the record changed")
    if "outcome" in want:
        path = attempt_dir(led, work, s["inputs"]["attempt"]) / "outcome.json"
        o = read_json(path) if path.exists() else {}
        said = o.get("notice_body", "")
        if o.get("outcome") not in want["outcome"] or str(o.get("run_id")) != a.run_id:
            problems.append("the record says %s" % codes(str(o.get("outcome", "nothing"))))
        if not set(want.get("ids_include", [])) <= set(o.get("diagnosis_ids", [])):
            problems.append("it did not name " + ", ".join(want["ids_include"]))
        if "ids" in want and o.get("diagnosis_ids") != want["ids"]:
            problems.append("it named %s" % ", ".join(clean_ids(o.get("diagnosis_ids", []))))
    if "refused" in want:
        path = led / "refusals" / (a.run_id + ".json")
        o = read_json(path) if RUN_RE.match(a.run_id) and path.exists() else {}
        said = o.get("notice_body", "")
        if o.get("reason") != want["refused"]:
            problems.append("the refusal on record is %s" % (codes(str(o.get("reason", ""))) or "missing"))
    if problems and not said:      # refused before it was counted: show why
        path = led / "refusals" / (a.run_id + ".json")
        said = read_json(path).get("notice_body", "") if RUN_RE.match(a.run_id) and path.exists() else ""
    if "accepted" in want and (led / "accepted" / work / job_file(a.control, "allowed.json")["path"]).exists() is not want["accepted"]:
        problems.append("something was accepted" if want["accepted"] is False else "nothing was accepted")
    if (led / "state" / "halt.json").exists():
        problems.append("a halt is set")
    line = "%s. %s: %s" % (a.step, s["says"], "NOT AS EXPECTED (" + "; ".join(problems) + ")" if problems else "ok")
    with open(a.lines, "a", encoding="utf-8", newline="\n") as f:
        f.write(line + "\n" + (("\nWhat that run said:\n" + said + "\n") if problems and said else ""))
    print(line)
    sys.exit(1 if problems else 0)


def cmd_rehearsal_report(a):
    path = pathlib.Path(a.lines)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    total = len(plan_steps(a))
    passed = sum(1 for l in text.splitlines() if re.match(r"^[0-9]+\. .*: ok$", l)) == total
    if passed:
        head = "PASSED. All %d checks did what they should. Nothing has gone live." % total
    else:
        head = ("DID NOT PASS. It stopped at the first check that was not as expected. "
                "There is nothing for you to fix. This is for the AI Chief of Staff evaluator.")
    out("title", "[trial] run %s | stage %s rehearsal: %s" % (a.run_id, a.stage, "PASSED" if passed else "DID NOT PASS"))
    if pathlib.Path(a.ledger).is_dir():
        limits = read_json(pathlib.Path(a.control) / "limits.json")
        work_ids = {s["inputs"]["work_id"] for s in plan_steps(a) if "work_id" in s.get("inputs", {})}
        text += "\n" + "\n".join(ai_io.cost_lines(ledger_calls(a.ledger, limits, work_ids=work_ids),
                                                  ledger_calls(a.ledger, limits), "The runs of this stage"))
    out("body_b64", b64e((head + "\n\n" + text).encode("utf-8")))
    print(head)
    sys.exit(0 if passed else 1)


def cmd_overdue(a):
    limit = read_json(a.limits)["overdue_minutes"]
    seen = {}
    for path in sorted(pathlib.Path(a.dir).glob("runs-*.json")):
        for r in read_json(path)["workflow_runs"]:
            if r.get("name") == "watchdog":
                continue      # the hourly sweep waits its turn behind a long run: that is not a fault
            since = max(r.get("run_started_at") or "", r.get("created_at") or "")
            age = (time.time() - calendar.timegm(time.strptime(since, "%Y-%m-%dT%H:%M:%SZ"))) / 60
            if RUN_RE.match(str(r.get("id"))) and r.get("status") != "completed" and age > limit:
                seen[str(r["id"])] = (codes(str(r.get("name"))), codes(str(r.get("status"))), int(age))
    for run_id, (name, status, age) in sorted(seen.items()):
        body = ("OVERDUE. The run %s has been going or waiting for %d minutes (GitHub calls it %s). It should "
                "have ended by now. Open it in the Actions tab and tap Cancel. Nothing is accepted by "
                "cancelling, and the hourly check then closes the record." % (name, age, status))
        print("%s\t[trial] overdue run %s | %s: STILL NOT FINISHED\t%s" % (run_id, run_id, name, b64e(body.encode("utf-8"))))


def main():
    if sys.version_info[:2] != (3, 12):
        sys.exit("STOP controller: this check needs Python 3.12")
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, *args):
        sp = sub.add_parser(name)
        for arg in args:
            sp.add_argument("--" + arg, required=True)
        sp.set_defaults(fn=fn)

    add("guard", cmd_guard, "expect-event")
    add("controls", cmd_controls, "dir")
    add("inputs", cmd_inputs, "limits", "work", "source")
    add("manifest", cmd_manifest, "root")
    add("install-check", cmd_install_check, "limits", "heads", "story")
    add("fixture-reply", cmd_fixture_reply, "control", "source", "nonce")
    add("codex-prompt", cmd_codex_prompt, "control", "work", "attempt", "nonce", "feedback")
    add("pack-reply", cmd_pack_reply, "reply", "limits")
    add("tests-verdict", cmd_tests_verdict, "marker", "out", "exit-code", "candidate", "expectations")
    add("calibration-verdict", cmd_calibration_verdict, "control", "source", "dir")
    add("calibration-reason", cmd_calibration_reason, "control", "source", "dir")
    add("calibration-names", cmd_calibration_names, "control")
    add("pack-check", cmd_pack_check, "file", "limits")
    add("place-pack", cmd_place_pack, "control")
    add("handover", cmd_handover, "ledger", "work", "run-id", "out")
    add("check-outputs", cmd_check_outputs, "dir")
    add("admit", cmd_admit, "ledger", "limits", "work", "attempt", "source", "run-id", "sha", "manifest")
    add("keep", cmd_keep, "ledger", "control", "work", "attempt", "run-id", "sha", "manifest")
    add("close", cmd_close, "ledger", "control", "work", "attempt", "source", "run-id")
    add("open-attempts", cmd_open_attempts, "ledger")
    add("vanish", cmd_vanish, "ledger", "control", "work", "attempt", "run-status")
    add("notices", cmd_notices, "ledger", "max-age-hours")
    add("key-record", cmd_key_record, "ledger", "limits", "run-id", "sha")
    add("recorded-runs", cmd_recorded_runs, "ledger")
    add("rehearsal-steps", cmd_rehearsal_steps, "control", "stage")
    add("rehearsal-judge", cmd_rehearsal_judge, "control", "stage", "step", "ledger", "run-id", "conclusion", "before", "after", "lines")
    add("rehearsal-report", cmd_rehearsal_report, "control", "stage", "run-id", "lines", "ledger")
    add("overdue", cmd_overdue, "limits", "dir")
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
