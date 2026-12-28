# FIXTURE: deliberately wrong. Cancelling a promise drops any later one that was already
# cancelled. Only test T15 can see it.


def open_promises(book):
    return [p for p in book["promises"] if p["status"] == "open"]


def cancel_promise(book, promise_id, reason, at):
    matches = [p for p in book["promises"] if p["id"] == promise_id]
    if len(matches) == 0:
        raise KeyError(promise_id)
    if matches[0]["status"] == "cancelled":
        raise ValueError("this promise is already cancelled")
    if reason.strip() == "":
        raise ValueError("a reason is required")
    new_promises = []
    seen = False
    for p in book["promises"]:
        if p["id"] == promise_id:
            seen = True
        if seen and p["status"] == "cancelled":
            continue
        item = {
            "id": p["id"],
            "text": p["text"],
            "due": p["due"],
            "status": p["status"],
            "history": [dict(e) for e in p["history"]],
        }
        if p["id"] == promise_id:
            item["status"] = "cancelled"
            item["history"].append({"at": at, "event": "cancelled", "reason": reason})
        new_promises.append(item)
    return {"promises": new_promises}


def history(book, promise_id):
    for p in book["promises"]:
        if p["id"] == promise_id:
            return p["history"]
    raise KeyError(promise_id)
