#!/usr/bin/env python3
"""Shared fixed code for every call to a paid AI: the plain reason a call failed, the search for a
key in anything that came back, and what the call cost. No network. No AI.

  sent         write down a call before it is made, at the most it could cost
  key-request  the one tiny question used by the key check
  key-judge    did that call prove that the key and the exact model work?
  outputs      hand the reason and the calls to the workflow

A call is written down BEFORE it is made, at its maximum. Only a reply that says what it used, or a
plain refusal, lowers that. So a call that is lost, cut off or cancelled is counted at its maximum.
Money is counted in whole millionths of a dollar: tokens x (dollars per million tokens).
"""
import argparse
import base64
import json
import math
import os
import pathlib
import re
import sys

NAMES = {"openai": "OpenAI", "anthropic": "Anthropic"}
AI_REASONS = {
    "KEY_NOT_SET": "no key is stored where this step looks for it",
    "KEY_NOT_USABLE": "the stored key is too short, or has a space, a line break or another character a key never has. It was not used. Paste it again",
    "BAD_KEY": "the key was not accepted. It was not pasted whole, or it has been deleted",
    "KEY_NOT_ALLOWED": "the key was recognised, but it is not allowed to do this",
    "NO_CREDIT": "the account has no credit left",
    "MONTHLY_LIMIT": "a monthly spending limit has been reached",
    "RATE_LIMIT": "too many requests in a short time (a rate limit)",
    "MODEL_NOT_AVAILABLE": "the chosen model is not available to this key",
    "WRONG_MODEL": "a different model answered",
    "DATA_RETENTION": "the account's data retention setting does not allow this model",
    "TIMEOUT": "no reply had started when the time limit was reached",
    "REPLY_CUT_OFF": "the reply had started, but the time limit cut it off",
    "DROPPED_CONNECTION": "the connection was dropped before the reply was complete",
    "NOT_REACHED": "the service could not be reached, and nothing was sent",
    "SERVICE_BUSY": "the service was too busy to answer",
    "SERVICE_FAULT": "the service had a fault of its own",
    "REQUEST_REFUSED": "the service refused the request",
    "EMPTY_REPLY": "the reply was empty",
    "OVERSIZED_REPLY": "the reply was too big",
    "REPLY_TOO_LONG": "the reply reached the limit on its length before it was finished",
    "NONSENSE_REPLY": "the reply was not in the required form",
    "AI_DECLINED": "the AI declined to answer",
    "KEY_IN_REPLY": "a key was found in what came back. It was thrown away, and was not stored or shown. Delete that key and make a new one",
    "FORBIDDEN_TOOL_OFFERED": "the test before the start showed that the builder would be offered a tool that is not allowed",
    "FORBIDDEN_TOOL_USED": "the builder's log shows a tool, app or web call, and none is allowed",
    "SECOND_CALL": "the builder made a second call to the model, and only one is allowed",
    "CALLS_NOT_COUNTED": "the number of calls to the model could not be counted",
    "OUTSIDE_CALL": "the test before the start showed the builder's software trying to reach another address",
    "PROOF_FAILED": "the test before the start did not go as it must (the run log says how)",
    "CLIENT_NOT_VERIFIED": "the builder's software could not be downloaded, or was not the approved copy",
    "CLIENT_FAULT": "the builder's software failed for another reason (the run log has its last lines)",
    "NOT_FINISHED": "the step was cancelled or cut short",
}
TOKEN_FIELDS = ("input", "cached", "cache_write", "output")


def read_json(path):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def write_json(path, obj):
    pathlib.Path(path).write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def say(code):
    """Plain words for a code such as OPENAI_BAD_KEY. Empty if it is not one of ours."""
    service, _, rest = code.partition("_")
    if service.lower() in NAMES and rest in AI_REASONS:
        return "%s: %s" % (NAMES[service.lower()], AI_REASONS[rest])
    return ""


# ---------------------------------------------------------------- why a call failed

def reason_of(status, text):
    """A refusal from either company, from its status and its words. The most exact sign comes first."""
    t = text.lower()

    def has(*words):
        return any(w in t for w in words)
    if has("spend_limit", "spend limit", "api usage limits", "organization_usage_limit"):
        return "MONTHLY_LIMIT"
    if has("credit_balance", "credit balance", "insufficient_quota", "quota exceeded", "billing_error") or status == 402:
        return "NO_CREDIT"
    if has("data retention"):
        return "DATA_RETENTION"
    if status == 401 or has("invalid_api_key", "authentication_error"):
        return "BAD_KEY"
    if has("model_not_found") or status == 404 or (status in (400, 403) and has("does not have access to model")):
        return "MODEL_NOT_AVAILABLE"
    if status == 403:
        return "KEY_NOT_ALLOWED"
    if status == 429 or has("rate_limit", "rate limit", "slow_down"):
        return "RATE_LIMIT"
    if status in (503, 529) or (status != 500 and has("overloaded", "at capacity", "high demand")):
        return "SERVICE_BUSY"
    if status and status >= 500:
        return "SERVICE_FAULT"
    if status and status >= 400:
        return "REQUEST_REFUSED"
    return ""


def http_reason(status, curl_exit, body):
    """For a plain web request: '' if a whole reply with status 200 arrived, or the reason."""
    if curl_exit in (5, 6, 7):
        return "NOT_REACHED"
    if curl_exit == 28:
        return "REPLY_CUT_OFF" if status == 200 else "TIMEOUT"
    if curl_exit == 63:
        return "OVERSIZED_REPLY"
    if curl_exit != 0 or status == 0:
        return "DROPPED_CONNECTION"
    if status == 200:
        return ""
    return reason_of(status, body) or "REQUEST_REFUSED"


# ---------------------------------------------------------------- keys

def usable_key(key):
    return re.fullmatch(r"[A-Za-z0-9_-]{20,400}", key or "") is not None


def holds_key(data, key):
    """Is the key, a good part of it, or anything shaped like a key, inside these bytes?"""
    if isinstance(data, str):
        data = data.encode("utf-8", "replace")
    data = re.sub(rb"\\+u00([0-7][0-9A-Fa-f])", lambda m: bytes([int(m.group(1), 16)]), data)
    flat = re.sub(rb"[\s\\\"']+", b"", data)
    if re.search(rb"sk-(?:proj|ant|svcacct|admin|None)-[A-Za-z0-9_-]{16,}", flat):
        return True
    if not key:
        return False
    raw = key.encode("utf-8")
    size = min(20, len(raw))
    if any(raw[i:i + size] in flat for i in range(len(raw) - size + 1)):
        return True
    if raw[::-1] in flat or raw.hex().encode("ascii") in flat.lower():
        return True
    for shift in range(3):       # base64 of the key, wherever it starts inside a longer text
        coded = base64.b64encode(b"\0" * shift + raw)
        core = coded[4 if shift else 0:-4]
        if len(core) >= 16 and (core in flat or core.replace(b"+", b"-").replace(b"/", b"_") in flat):
            return True
    return False


# ---------------------------------------------------------------- money

def settings_of(limits, what):
    """(service, model, most tokens out, most bytes in) for one kind of call. A token is never
    shorter than one byte, so the bytes sent are never fewer than the tokens charged for them."""
    if what == "builder":
        s = limits["builder"]
        return "openai", s["model"], s["output_max_tokens"], s["request_max_bytes"]
    if what == "checker":
        s = limits["review"]
        return "anthropic", s["model"], s["max_tokens"], s["request_max_bytes"]
    k = limits["key_check"]
    service = {"key-openai": "openai", "key-anthropic": "anthropic"}[what]
    return service, limits["builder" if service == "openai" else "review"]["model"], k["max_tokens"], k["request_max_bytes"]


def most(limits, what):
    """A call at the most it could cost: every byte in at the dearest input price, every token out."""
    service, model, tokens_out, bytes_in = settings_of(limits, what)
    p = limits["prices"][model]
    micro = math.ceil(tokens_out * p["output"] + bytes_in * max(p["input"], p["cache_write"]))
    return {"what": what, "service": service, "model": model, "known": False, "micro_usd": micro,
            "input": None, "cached": None, "cache_write": None, "output": None}


def exact(limits, what, usage):
    """A call at its real cost, or at the maximum if the reply did not say what it used."""
    if not isinstance(usage, dict) or any(type(usage.get(f)) is not int or usage[f] < 0 for f in TOKEN_FIELDS):
        return most(limits, what)
    service, model, _, _ = settings_of(limits, what)
    p = limits["prices"][model]
    micro = math.ceil(usage["input"] * p["input"] + usage["cached"] * p["cached_input"]
                      + usage["cache_write"] * p["cache_write"] + usage["output"] * p["output"])
    return dict({"what": what, "service": service, "model": model, "known": True, "micro_usd": micro},
                **{f: usage[f] for f in TOKEN_FIELDS})


def free(limits, what):
    """A call that was refused (400 to 499), or never sent. A fault of the service's own (500 and up) is
    not in here: it is counted at the most it could be, because no page says that it is free."""
    return exact(limits, what, dict.fromkeys(TOKEN_FIELDS, 0))


def openai_usage(u):
    """From a Responses reply or from the client's log. A cache-written token may be counted twice
    here (as input and as a write), so the figure can be a little high and is never low."""
    if not isinstance(u, dict):
        return None
    d = u.get("input_tokens_details") if isinstance(u.get("input_tokens_details"), dict) else {}
    cached = u.get("cached_input_tokens", d.get("cached_tokens", 0))
    written = u.get("cache_write_input_tokens", d.get("cache_write_tokens", 0))
    if type(u.get("input_tokens")) is not int or type(cached) is not int or cached > u["input_tokens"]:
        return None
    return {"input": u["input_tokens"] - cached, "cached": cached, "cache_write": written, "output": u.get("output_tokens")}


def anthropic_usage(u):
    if not isinstance(u, dict):
        return None
    return {"input": u.get("input_tokens"), "cached": u.get("cache_read_input_tokens") or 0,
            "cache_write": u.get("cache_creation_input_tokens") or 0, "output": u.get("output_tokens")}


def read_calls(path):
    path = pathlib.Path(path)
    return read_json(path) if path.exists() else []


def write_down(path, limits, what):
    write_json(path, read_calls(path) + [most(limits, what)])


def settle(path, entry):
    """Replace the newest call on the list, now that its cost is known."""
    calls = read_calls(path)
    write_json(path, calls[:-1] + [entry])


def good_calls(calls):
    """A list of calls handed on by another job: is it one that this file could have written?"""
    return isinstance(calls, list) and len(calls) <= 20 and all(
        isinstance(c, dict) and c.get("service") in NAMES and type(c.get("known")) is bool
        and type(c.get("micro_usd")) is int and c["micro_usd"] >= 0 and isinstance(c.get("model"), str) for c in calls)


def add_up(calls):
    """{service: [millionths of a dollar, is every part of it exact?]}"""
    total = {s: [0, True] for s in NAMES}
    for c in calls:
        total[c["service"]][0] += c["micro_usd"]
        total[c["service"]][1] = total[c["service"]][1] and c["known"]
    return total


def dollars(micro):
    return "$%.4f" % (math.ceil(micro / 100) / 10000)


def figures(calls):
    """One figure when every call gave its size. Two when any did not: what is known, and the most it could be."""
    known, most_of_all = sum(c["micro_usd"] for c in calls if c["known"]), sum(c["micro_usd"] for c in calls)
    if all(c["known"] for c in calls):
        return dollars(known)
    return "known %s, at most %s" % (dollars(known), dollars(most_of_all))


def cost_lines(calls, every, this="This run"):
    """calls = the calls of this run. every = every call on record, these included. A call may carry "run", which names its run."""
    lines = []
    for service in NAMES:
        mine = [c for c in calls if c["service"] == service]
        if not mine:
            continue
        parts = []
        for c in mine:
            parts.append("%s, %s" % (c["model"], ("%d tokens in, %d cached, %d out" % (
                c["input"] + c["cached"] + c["cache_write"], c["cached"], c["output"])) if c["known"] else
                "size not known, so counted at the most it could be"))
        lines.append("- %s: %s for %d call%s (%s)" % (NAMES[service], figures(mine), len(mine), "" if len(mine) == 1 else "s", "; ".join(parts)))
    head = ["COST. %s:" % this] + lines if lines else ["COST. %s: nothing. No paid AI was called." % this]
    for words, chosen in (("Known to be spent", [c for c in every if c["known"]]), ("The most it could be", every)):
        head.append("%s since this project was set up: %s (%s)." % (words, dollars(sum(c["micro_usd"] for c in chosen)), ", ".join(
            "%s %s" % (NAMES[s], dollars(sum(c["micro_usd"] for c in chosen if c["service"] == s))) for s in NAMES)))
    lost = [c for c in every if not c["known"]]
    if lost:
        head.append("The two differ because %d call%s gave no size, or may never have been sent. Counted at the most: %s." % (
            len(lost), "" if len(lost) == 1 else "s", "; ".join(sorted({c.get("run") or "this run" for c in lost}))))
    return head


# ---------------------------------------------------------------- the key check

def key_request(limits, service):
    k = limits["key_check"]
    question = "Reply with the one word READY."
    if service == "openai":
        s = limits["builder"]
        return {"model": s["model"], "input": question, "max_output_tokens": k["max_tokens"],
                "reasoning": {"effort": s["effort"]}, "store": False, "stream": False}
    s = limits["review"]
    return {"model": s["model"], "max_tokens": k["max_tokens"], "thinking": {"type": "adaptive"},
            "output_config": {"effort": s["effort"]}, "messages": [{"role": "user", "content": question}]}


def same_model(said, wanted):
    """The exact name, or that name with a date after it (OpenAI may add the date)."""
    return isinstance(said, str) and re.fullmatch(re.escape(wanted) + r"(-20\d\d-\d\d-\d\d)?", said) is not None


def key_judge(limits, service, status, curl_exit, data, key):
    """(reason or '', the call as it should be recorded). A reply that ran into the small length limit
    still proves the key and the model."""
    what = "key-" + service
    if holds_key(data, key):
        return "KEY_IN_REPLY", most(limits, what)
    why = http_reason(status, curl_exit, data.decode("utf-8", "replace"))
    if why:
        refused = curl_exit == 0 and 400 <= status < 500
        return why, free(limits, what) if refused or why == "NOT_REACHED" else most(limits, what)
    try:
        r = json.loads(data)
    except ValueError:
        r = None
    if not isinstance(r, dict):
        return ("NONSENSE_REPLY" if data.strip() else "EMPTY_REPLY"), most(limits, what)
    entry = exact(limits, what, openai_usage(r.get("usage")) if service == "openai" else anthropic_usage(r.get("usage")))
    wanted = settings_of(limits, what)[1]
    if not same_model(r.get("model"), wanted):
        return ("WRONG_MODEL" if isinstance(r.get("model"), str) else "NONSENSE_REPLY"), entry
    if service == "openai":
        ok = r.get("status") == "completed" or (r.get("status") == "incomplete" and isinstance(r.get("incomplete_details"), dict)
                                                and r["incomplete_details"].get("reason") == "max_output_tokens")
    else:
        ok = r.get("stop_reason") in ("end_turn", "max_tokens")
    return ("" if ok else "AI_DECLINED"), entry


def cmd_sent(a):
    write_down(a.calls, read_json(a.limits), a.what)


def cmd_key_request(a):
    limits = read_json(a.limits)
    data = json.dumps(key_request(limits, a.service)).encode("utf-8")
    if len(data) > limits["key_check"]["request_max_bytes"]:
        sys.exit("STOP key check: the question is too long")
    pathlib.Path(a.out).write_bytes(data)


def cmd_key_judge(a):
    limits = read_json(a.limits)
    path = pathlib.Path(a.response)
    data = path.read_bytes() if path.exists() else b""
    status = int(a.http_status) if a.http_status.isdigit() else 0
    why, entry = key_judge(limits, a.service, status, int(a.curl_exit), data, os.environ.get("AI_KEY", ""))
    settle(a.calls, entry)
    pathlib.Path(a.reason).write_text((a.service.upper() + "_" + why) if why else "", encoding="ascii")
    print("%s: %s" % (NAMES[a.service], ("STOP " + AI_REASONS[why]) if why else "the key and the exact model %s work" % entry["model"]))


def cmd_outputs(a):
    reason = pathlib.Path(a.reason).read_text(encoding="ascii").strip() if pathlib.Path(a.reason).exists() else ""
    calls = base64.b64encode(json.dumps(read_calls(a.calls), sort_keys=True).encode("ascii")).decode("ascii")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="ascii", newline="\n") as f:
        f.write("reason=%s\ncalls_b64=%s\n" % (re.sub(r"[^A-Z_]", "", reason), calls))


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, *args):
        sp = sub.add_parser(name)
        for arg in args:
            sp.add_argument("--" + arg, required=True)
        sp.set_defaults(fn=fn)

    add("sent", cmd_sent, "limits", "what", "calls")
    add("key-request", cmd_key_request, "limits", "service", "out")
    add("key-judge", cmd_key_judge, "limits", "service", "http-status", "curl-exit", "response", "calls", "reason")
    add("outputs", cmd_outputs, "reason", "calls")
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
