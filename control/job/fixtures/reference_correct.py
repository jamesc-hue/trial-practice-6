# FIXTURE: correct reference. Used only to prove the fixed tests can pass something.
# The builder and the checker are never shown this file as a reference.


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
    for p in book["promises"]:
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
