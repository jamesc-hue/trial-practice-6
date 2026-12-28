#!/usr/bin/env python3
"""Fixed check: is the builder's reply exactly one permitted Python file?

The reply is read as DATA. Nothing in it is executed here.
Always writes validate.json. Writes candidate.py only when the reply is a permitted file.
The file that is tested, reviewed and kept is the normalised text written here
(comments removed, layout regularised), never the builder's raw text.

Rules (the same IDs are sent back to the builder as feedback):
  V01 one JSON object and nothing else, valid UTF-8, within the size limit
  V02 exactly the keys of the file form or of the stop form
  V03 the run reference (nonce) is the one issued for this run
  V04 the path is the one named in the assignment
  V05 content is plain ASCII text within the size and line limits
  V06 content is valid Python 3.12
  V07 exactly the named top-level functions with exactly the named parameters
  V08 only permitted syntax and permitted constants
  V09 only permitted names
  V10 only permitted method names, and no attribute assignment
  V11 "untested" is a short non-empty statement
"""
import argparse
import ast
import builtins
import hashlib
import json
import pathlib
import sys

NODES = {
    "Module", "FunctionDef", "arguments", "arg", "Return", "Assign", "AugAssign", "AnnAssign",
    "For", "While", "If", "Raise", "Pass", "Break", "Continue", "Expr",
    "Call", "keyword", "Name", "Load", "Store", "Constant", "List", "Tuple", "Dict", "Set",
    "Subscript", "Slice", "Attribute", "Starred",
    "BoolOp", "And", "Or", "UnaryOp", "Not", "USub", "UAdd",
    "BinOp", "Add", "Sub", "Mult", "Div", "FloorDiv", "Mod",
    "Compare", "Eq", "NotEq", "Lt", "LtE", "Gt", "GtE", "Is", "IsNot", "In", "NotIn",
    "IfExp", "ListComp", "DictComp", "SetComp", "GeneratorExp", "comprehension",
    "JoinedStr", "FormattedValue",
}
FILE_KEYS = {"nonce", "path", "content", "untested"}
STOP_KEYS = {"nonce", "kind", "stop"}
STOP_KINDS = ("OBJECTIVE_UNCLEAR", "CANNOT_MEET_FILE_RULES")


class Refused(Exception):
    def __init__(self, rule):
        super().__init__(rule)
        self.rule = rule


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def no_duplicate_keys(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def parse_reply(raw, max_bytes):
    if len(raw) > max_bytes:
        raise Refused("V01")
    try:
        text = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise Refused("V01")
    if text.startswith("```"):
        lines = text.split("\n")
        if len(lines) < 3 or lines[0].strip() not in ("```", "```json") or lines[-1].strip() != "```":
            raise Refused("V01")
        text = "\n".join(lines[1:-1]).strip()
    try:
        obj = json.loads(text, object_pairs_hook=no_duplicate_keys)
    except (ValueError, RecursionError):
        raise Refused("V01")
    if not isinstance(obj, dict):
        raise Refused("V01")
    return obj


def short_text(value, limit=500):
    return isinstance(value, str) and 0 < len(value.strip()) <= limit


def check_tree(tree, allowed):
    """Return the sorted list of rule IDs the tree breaks."""
    failed = set()
    funcs = allowed["functions"]
    safe = set(allowed["builtins"])
    methods = set(allowed["methods"])
    chars = set(allowed["string_characters"])
    max_str = allowed["max_string_constant"]
    texts, numbers = allowed.get("text_constants"), allowed.get("number_constants")      # lists, for a job that names them
    builtin_names = set(dir(builtins))

    body = tree.body
    defs = [n for n in body if isinstance(n, ast.FunctionDef)]
    if len(defs) != len(body) or sorted(n.name for n in defs) != sorted(funcs):
        failed.add("V07")
    for n in defs:
        a = n.args
        if ([x.arg for x in a.args] != funcs.get(n.name) or a.posonlyargs or a.kwonlyargs
                or a.vararg or a.kwarg or a.defaults or a.kw_defaults or n.decorator_list
                or getattr(n, "type_params", [])):
            failed.add("V07")

    top = {id(n) for n in body}
    bound = set(funcs)
    for params in funcs.values():
        bound.update(params)
    loads = []
    for node in ast.walk(tree):
        kind = type(node).__name__
        if kind not in NODES:
            failed.add("V08")
            continue
        if isinstance(node, ast.FunctionDef) and id(node) not in top:
            failed.add("V08")
        elif isinstance(node, ast.Expr) and not isinstance(node.value, ast.Call):
            failed.add("V08")
        elif isinstance(node, ast.comprehension) and node.is_async:
            failed.add("V08")
        elif isinstance(node, ast.Constant):
            v = node.value
            if isinstance(v, str):
                if len(v) > max_str or not set(v) <= chars or (texts is not None and v not in texts):
                    failed.add("V08")
            elif not (v is None or isinstance(v, (bool, int, float))):
                failed.add("V08")
            elif numbers is not None and type(v) in (int, float) and (type(v) is float or v not in numbers):
                failed.add("V08")
        elif isinstance(node, ast.Attribute):
            if not isinstance(node.ctx, ast.Load) or node.attr not in methods:
                failed.add("V10")
        elif isinstance(node, ast.Name):
            if "__" in node.id:
                failed.add("V09")
            elif isinstance(node.ctx, ast.Store):
                if node.id in builtin_names:
                    failed.add("V09")
                bound.add(node.id)
            else:
                loads.append(node.id)
    for name in loads:
        if name not in safe and name not in bound:
            failed.add("V09")
    return sorted(failed)


def validate(raw, nonce, allowed, limits):
    report = {
        "status": "REFUSED",
        "rules_failed": [],
        "nonce": nonce,
        "raw_sha256": sha256_hex(raw),
        "raw_bytes": len(raw),
    }
    try:
        obj = parse_reply(raw, limits["reply_max_bytes"])
        keys = set(obj)
        if keys not in (FILE_KEYS, STOP_KEYS):
            raise Refused("V02")
        if obj["nonce"] != nonce:
            raise Refused("V03")
        if keys == STOP_KEYS:
            if not short_text(obj["stop"]) or obj["kind"] not in STOP_KINDS:
                raise Refused("V02")
            report["status"] = "STOP"
            report["kind"] = obj["kind"]
            report["stop"] = obj["stop"].strip()
            return report, None
        if obj["path"] != allowed["path"]:
            raise Refused("V04")
        content = obj["content"]
        if not isinstance(content, str):
            raise Refused("V05")
        content = content.replace("\r\n", "\n")
        # Characters first: a broken character (a lone surrogate) cannot be encoded, so it must be
        # refused before anything tries. After this line every character is one plain ASCII byte.
        if any(not (c in "\n\t" or 32 <= ord(c) <= 126) for c in content):
            raise Refused("V05")
        if len(content) > limits["candidate_max_bytes"] or content.count("\n") + 1 > limits["candidate_max_lines"]:
            raise Refused("V05")
        if not short_text(obj["untested"]):
            raise Refused("V11")
        try:
            tree = ast.parse(content, filename=allowed["path"], mode="exec")
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            raise Refused("V06")
        failed = check_tree(tree, allowed)
        if failed:
            report["rules_failed"] = failed
            return report, None
        try:
            canonical = ast.unparse(tree) + "\n"
            again = ast.parse(canonical, filename=allowed["path"], mode="exec")
            same = ast.dump(again) == ast.dump(tree)
            data = canonical.encode("ascii")
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            raise Refused("V06")
        if not same or check_tree(again, allowed):
            raise Refused("V06")
        report["status"] = "CANDIDATE"
        report["canonical_sha256"] = sha256_hex(data)
        report["canonical_bytes"] = len(data)
        report["untested"] = obj["untested"].strip()
        return report, data
    except Refused as exc:
        report["rules_failed"] = [exc.rule]
        return report, None


def main():
    if sys.version_info[:2] != (3, 12):
        sys.exit("STOP validate: this check needs Python 3.12")
    p = argparse.ArgumentParser()
    p.add_argument("--reply", required=True)
    p.add_argument("--nonce", required=True)
    p.add_argument("--allowed", required=True)
    p.add_argument("--limits", required=True)
    p.add_argument("--out-dir", required=True)
    a = p.parse_args()
    allowed = json.loads(pathlib.Path(a.allowed).read_text(encoding="utf-8"))
    limits = json.loads(pathlib.Path(a.limits).read_text(encoding="utf-8"))
    report, data = validate(pathlib.Path(a.reply).read_bytes(), a.nonce, allowed, limits)
    out = pathlib.Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if data is not None:
        (out / "candidate.py").write_bytes(data)
    (out / "validate.json").write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print("validate: " + report["status"] + " " + ",".join(report["rules_failed"]))


if __name__ == "__main__":
    main()
