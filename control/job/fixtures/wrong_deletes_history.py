# FIXTURE: deliberately wrong. It "cancels" a promise by deleting it, so its history is lost.
# The fixed tests must refuse this file. If they do not, the tests are broken.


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
    kept = []
    for p in book["promises"]:
        if p["id"] != promise_id:
            kept.append({
                "id": p["id"],
                "text": p["text"],
                "due": p["due"],
                "status": p["status"],
                "history": [dict(e) for e in p["history"]],
            })
    return {"promises": kept}


def history(book, promise_id):
    for p in book["promises"]:
        if p["id"] == promise_id:
            return p["history"]
    raise KeyError(promise_id)
