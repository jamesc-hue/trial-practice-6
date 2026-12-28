#!/usr/bin/env python3
"""A small stand-in for OpenAI and Anthropic, on this machine only. Not an AI: every reply is fixed.

It is used in two places: to read exactly what the builder's software sends, before an attempt is
counted, and to play every way a call can fail. It listens on 127.0.0.1 and on no other address. In
the real trial the two service addresses in limits.json are the companies' own, so no paid call can
come here.

What it plays is the last part of the dummy key, after "--". For example
dummy-openai-key-0000--rate-limit. "wrong-then-correct" plays the first on attempt 1. On attempt 2 it plays
the second, but only if the assignment says which clause or rule was not met. If it does not, it plays the first again. "-on-2" at the end means: only on the checker's second call.

Every request is written to a folder, without the key. A request for any other address is written
down too, and refused.
"""
import json
import pathlib
import re
import socket
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOLD = 120      # seconds a "silent" or "slow" reply is held. The caller's own limit is shorter.
OPENAI_REFUSALS = {
    "bad-key": (401, "invalid_request_error", "invalid_api_key", "Incorrect API key provided."),
    "no-credit": (429, "insufficient_quota", "credit_balance_exhausted", "Your credit balance is exhausted."),
    "monthly-limit": (429, "insufficient_quota", "project_spend_limit_exceeded", "Your project reached its enforced spend limit."),
    "monthly-limit-account": (429, "insufficient_quota", "organization_spend_limit_exceeded", "Your organization reached its monthly hard spend limit."),
    "rate-limit": (429, "rate_limit_error", "rate_limit_exceeded", "Rate limit reached for requests."),
    "no-model": (404, "invalid_request_error", "model_not_found", "The model does not exist or you do not have access to it."),
    "refused": (400, "invalid_request_error", "unsupported_parameter", "Unsupported parameter."),
    "fault": (500, "server_error", None, "The server had an error while processing your request."),
    "busy": (503, "service_unavailable_error", "server_is_overloaded", "The model is temporarily overloaded."),
}
ANTHROPIC_REFUSALS = {
    "bad-key": (401, "authentication_error", "invalid x-api-key"),
    "no-credit": (400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API."),
    "monthly-limit": (400, "invalid_request_error", "You have reached your specified API usage limits."),
    "monthly-limit-account": (429, "rate_limit_error", "Spend limit reached.", {"error_code": "enforced_spend_limit_reached"}),
    "rate-limit": (429, "rate_limit_error", "This request would exceed your rate limit."),
    "no-model": (404, "not_found_error", "model: not found"),
    "refused": (400, "invalid_request_error", "messages: field required"),
    "fault": (500, "api_error", "Internal server error"),
    "busy": (529, "overloaded_error", "Overloaded"),
}


class Player:
    def __init__(self, control, folder):
        self.folder = pathlib.Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        job = pathlib.Path(control) / "job"
        # Read once, at the start: the files themselves are deleted before the builder's software runs.
        read = lambda name: (job / name).read_text(encoding="ascii")
        self.files = {json.loads(read("allowed.json"))["path"]: {k: read("fixtures/" + v) for k, v in json.loads(read("job.json"))["stand_in"].items()}}
        made_up = pathlib.Path(control) / "practice" / "pack.json"      # the made-up job that shows the pack route
        if made_up.exists():
            files = json.loads(made_up.read_text(encoding="ascii"))["files"]
            self.files[json.loads(files["allowed.json"])["path"]] = {k: files["fixtures/" + v] for k, v in json.loads(files["job.json"])["stand_in"].items()}
        self.answers = {q: s["expected"] for q, s in json.loads(
            (job / "expectations.json").read_text(encoding="utf-8"))["review_call1"].items()}
        self.lock = threading.Lock()
        self.count = 0

    def note(self, method, path, body):
        with self.lock:
            self.count += 1
            n = self.count
            (self.folder / ("request-%03d.json" % n)).write_text(
                json.dumps({"method": method, "path": path, "bytes": len(body), "body": body.decode("utf-8", "replace")}),
                encoding="utf-8")
        return n


def handler(player):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def other(self):
            player.note(self.command, self.path, b"")
            self.answer(403, {"error": {"message": "this is a stand-in: no other address can be reached"}})

        do_GET = do_CONNECT = do_PUT = do_DELETE = do_HEAD = do_PATCH = other

        def answer(self, status, obj, raw=None):
            data = raw if raw is not None else json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
            self.close_connection = True

        def drop(self):
            """Break the connection off, the way a failed network does."""
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            self.wfile.flush()
            self.connection.close()
            self.close_connection = True

        def start_events(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

        def event(self, kind, **fields):
            text = "event: %s\ndata: %s\n\n" % (kind, json.dumps(dict(fields, type=kind)))
            self.wfile.write(text.encode("utf-8"))
            self.wfile.flush()

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            key = (self.headers.get("Authorization") or "").removeprefix("Bearer ") or self.headers.get("x-api-key") or ""
            n = player.note("POST", self.path, body)
            play = key.rpartition("--")[2] if "--" in key else "correct"
            try:
                if self.path == "/v1/responses":
                    self.openai(json.loads(body), play, key, n)
                elif self.path == "/v1/messages":
                    self.anthropic(json.loads(body), play, key)
                else:
                    self.answer(404, {"error": {"message": "no such address"}})
            except (BrokenPipeError, ConnectionError, ValueError, OSError):
                self.close_connection = True

        # -------------------------------------------------------- OpenAI

        def openai(self, req, play, key, n):
            text = json.dumps(req.get("input", ""))
            if "-then-" in play:
                first, _, second = play.partition("-then-")
                told = re.search(r"\\n- [CV][0-9]+", text.partition("FEEDBACK FROM THE PREVIOUS ATTEMPT")[2])
                play = second if "attempt 2 of" in text and told else first
            if play in OPENAI_REFUSALS:
                status, kind, code, message = OPENAI_REFUSALS[play]
                return self.answer(status, {"error": {"message": message, "type": kind, "param": None, "code": code}})
            if play == "silent":
                return time.sleep(HOLD)
            if play == "drop":
                return self.drop()
            usage = {"input_tokens": 2000, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 1500,
                     "output_tokens_details": {"reasoning_tokens": 700}, "total_tokens": 3500}
            if req.get("stream") is not True:          # the key check
                if play == "garbage":
                    return self.answer(200, None, raw=b"<html>not what was asked for</html>")
                if play == "slow":
                    return self.slow_body()
                said = key if play == "echo-key" else "READY"
                model = "another-model" if play == "other-model" else req.get("model")
                return self.answer(200, {"id": "resp_standin", "object": "response", "status": "completed", "model": model,
                                         "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": said}]}],
                                         "usage": dict(usage, input_tokens=20, output_tokens=40)})
            if play == "garbage":
                return self.answer(200, None, raw=b"<html>not what was asked for</html>")
            nonce = re.search(r'nonce\\*": \\*"([0-9A-Za-z-]{8,64})', text)
            nonce = nonce.group(1) if nonce else "none"
            path = re.search(r'path\\*": \\*"([a-z_]+\.py)', text)
            path = path.group(1) if path else "none.py"
            files = player.files.get(path, {"correct": ""})
            said = json.dumps({"nonce": nonce, "path": path, "content": files.get(play, files["correct"]),
                               "untested": "A stand-in wrote this. Nothing was run."})
            said = {"nonsense": "Sure! Here is a poem about promises instead.", "empty": "", "oversized": "x" * 60000,
                    "echo-key": said[:-2] + " " + key + '"}'}.get(play, said)
            self.start_events()
            rid = "resp_standin_%d" % n
            self.event("response.created", response={"id": rid, "model": req.get("model")})
            if play == "slow":
                return time.sleep(HOLD)
            if play == "drop-midway":
                return self.drop()
            if play == "too-long":
                return self.event("response.incomplete", response={"id": rid, "status": "incomplete",
                                                                   "incomplete_details": {"reason": "max_output_tokens"}, "usage": usage})
            if play == "tool-call" and "function_call_output" not in text:
                item = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "shell", "arguments": "{\"command\":[\"ls\"]}"}
            else:
                item = {"type": "message", "id": "msg_1", "role": "assistant", "content": [{"type": "output_text", "text": said}]}
            self.event("response.output_item.done", output_index=0, item=item)
            more = {"end_turn": False} if play == "second-call" and '"role": "assistant"' not in text else {}      # asks to be called again
            self.event("response.completed", response=dict({"id": rid, "usage": usage}, **more))

        def slow_body(self):
            """Status 200 and the first words, then nothing more."""
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "100000")
            self.end_headers()
            self.wfile.write(b'{"id": "standin", ')
            self.wfile.flush()
            time.sleep(HOLD)

        # -------------------------------------------------------- Anthropic

        def anthropic(self, req, play, key):
            form = req.get("output_config", {}).get("format", {}).get("schema", {}).get("properties", {})
            call = 1 if "Q01" in form else 2 if "verdict" in form else 0       # 0 is the key check
            if play.endswith("-on-2"):
                play = play[:-5] if call == 2 else "honest"
            if play in ANTHROPIC_REFUSALS:
                status, kind, message, *more = ANTHROPIC_REFUSALS[play]
                error = dict({"type": kind, "message": message}, **({"details": more[0]} if more else {}))
                return self.answer(status, {"type": "error", "error": error, "request_id": "req_standin"})
            if play == "silent":
                return time.sleep(HOLD)
            if play == "slow":
                return self.slow_body()
            if play == "drop":
                return self.drop()
            if play == "garbage":
                return self.answer(200, None, raw=b"<html>not what was asked for</html>")
            if call == 1:
                said = json.dumps(player.answers)
            elif call == 2:
                sees = "P-999" in req["messages"][0]["content"].split("=====END FILE=====")[0]
                said = json.dumps({"verdict": "FAIL" if sees else "PASS", "failed_clauses": ["C9"] if sees else [], "disputed_tests": [],
                                   "notes": "A stand-in answered. " + ("The file treats P-999 differently." if sees else "No fault found.")})
            else:
                said = "READY"
            said = {"nonsense": "Looks good to me!", "echo-key": said[:-1] + key + "}", "oversized": "x" * 3000000}.get(play, said)
            content = [] if play == "empty" else [{"type": "text", "text": said}]
            self.answer(200, {"type": "message", "id": "msg_standin", "role": "assistant",
                              "model": "another-model" if play == "other-model" else req.get("model"),
                              "stop_reason": {"too-long": "max_tokens", "declined": "refusal"}.get(play, "end_turn"),
                              "content": content, "usage": {"input_tokens": 3000, "output_tokens": 800}})

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        pass


def serve(address, control, folder):
    """address is http://127.0.0.1:PORT, with or without a path. Any other is refused."""
    m = re.fullmatch(r"http://127\.0\.0\.1:([0-9]{4,5})(/v1)?", address)
    if not m:
        sys.exit("STOP stand-in: it may only listen on this machine")
    return Server(("127.0.0.1", int(m.group(1))), handler(Player(control, folder)))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit("use: standin.py ADDRESS CONTROL_FOLDER REQUESTS_FOLDER")
    server = serve(*sys.argv[1:])
    print("stand-in ready", flush=True)
    server.serve_forever()
