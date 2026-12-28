"""Fixed tests T01-T15 for objective W-0001. Invented data only.

Each test takes the candidate module and raises AssertionError if the candidate is wrong.
Each test builds its own fresh book, so no test depends on another.
"""

ORDER = ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15"]

REASON = "Venue list no longer needed; event moved online"
AT = "2027-04-28T09:30:00Z"
MADE_1 = {"at": "2027-04-20T10:00:00Z", "event": "made", "reason": ""}
MADE_2 = {"at": "2027-04-21T16:15:00Z", "event": "made", "reason": ""}
CANCELLED_1 = {"at": AT, "event": "cancelled", "reason": REASON}


def book():
    return {
        "promises": [
            {
                "id": "P-001",
                "text": "Send Alma Finch the venue list",
                "due": "2027-05-05",
                "status": "open",
                "history": [dict(MADE_1)],
            },
            {
                "id": "P-002",
                "text": "Return the hall keys to Tobias Wren",
                "due": "2027-05-09",
                "status": "open",
                "history": [dict(MADE_2)],
            },
        ]
    }


def _ids(promises):
    return [p["id"] for p in promises]


def _find(a_book, promise_id):
    hits = [p for p in a_book["promises"] if p["id"] == promise_id]
    assert len(hits) == 1, "expected %s exactly once, found %d" % (promise_id, len(hits))
    return hits[0]


def _cancelled(m):
    return m.cancel_promise(book(), "P-001", REASON, AT)


def _raises(expected, fn, *args):
    try:
        fn(*args)
    except expected:
        return
    except Exception as exc:
        raise AssertionError("wrong error: " + type(exc).__name__)
    raise AssertionError("no error was raised")


def t01(m):
    assert _ids(m.open_promises(book())) == ["P-001", "P-002"]


def t02(m):
    assert "P-001" not in _ids(m.open_promises(_cancelled(m)))


def t03(m):
    new = _cancelled(m)
    assert _ids(m.open_promises(new)) == ["P-002"]
    assert _find(new, "P-002") == book()["promises"][1]


def t04(m):
    new = _cancelled(m)
    assert _ids(new["promises"]) == ["P-001", "P-002"]
    assert _find(new, "P-001")["status"] == "cancelled"


def t05(m):
    p = _find(_cancelled(m), "P-001")
    assert p["id"] == "P-001"
    assert p["text"] == "Send Alma Finch the venue list"
    assert p["due"] == "2027-05-05"


def t06(m):
    p = _find(_cancelled(m), "P-001")
    assert len(p["history"]) >= 1
    assert p["history"][0] == MADE_1


def t07(m):
    p = _find(_cancelled(m), "P-001")
    assert len(p["history"]) == 2
    assert p["history"][1] == CANCELLED_1


def t08(m):
    original = book()
    new = m.cancel_promise(original, "P-001", REASON, AT)
    assert original == book()
    assert new is not original


def t09(m):
    original = book()
    _raises(KeyError, m.cancel_promise, original, "P-404", REASON, AT)
    assert original == book()


def t10(m):
    new = _cancelled(m)
    _raises(ValueError, m.cancel_promise, new, "P-001", "A second reason", "2027-04-29T08:00:00Z")
    assert len(_find(new, "P-001")["history"]) == 2


def t11(m):
    original = book()
    _raises(ValueError, m.cancel_promise, original, "P-001", "", AT)
    _raises(ValueError, m.cancel_promise, original, "P-001", "   ", AT)
    assert original == book()


def t12(m):
    new = _cancelled(m)
    assert list(m.history(new, "P-001")) == [MADE_1, CANCELLED_1]
    assert list(m.history(book(), "P-002")) == [MADE_2]
    _raises(KeyError, m.history, book(), "P-404")


def t13(m):
    first = _cancelled(m)
    kept = {"promises": [dict(p, history=[dict(e) for e in p["history"]]) for p in first["promises"]]}
    second = m.cancel_promise(first, "P-002", "Keys already returned", "2027-05-01T12:00:00Z")
    assert _ids(second["promises"]) == ["P-001", "P-002"]
    assert _find(second, "P-001") == _find(kept, "P-001")
    assert _find(second, "P-001")["history"] == [MADE_1, CANCELLED_1]
    assert _find(second, "P-002")["history"] == [
        MADE_2, {"at": "2027-05-01T12:00:00Z", "event": "cancelled", "reason": "Keys already returned"}]


def t14(m):
    longer = book()
    again = {"at": "2027-04-25T11:45:00Z", "event": "made", "reason": ""}
    longer["promises"][1]["history"].append(dict(again))
    p = _find(m.cancel_promise(longer, "P-002", REASON, AT), "P-002")
    assert p["history"] == [MADE_2, again, CANCELLED_1]


def t15(m):
    made = [{"at": "2027-04-0%dT09:00:00Z" % n, "event": "made", "reason": ""} for n in range(1, 6)]
    rows = [("P-101", "Post Oona Birch the seating plan", "2027-05-11", made[:1]),
            ("P-102", "Ask Kit Marlow about the piano", "2027-05-12", made),
            ("P-103", "Book the van for Saturday", "2027-05-13", made[:2])]
    want = {"promises": [{"id": i, "text": t, "due": d, "status": "open", "history": [dict(e) for e in h]}
                         for i, t, d, h in rows]}
    now = {"promises": [dict(p, history=[dict(e) for e in p["history"]]) for p in want["promises"]]}
    for n in (2, 1, 0):
        at, reason = "2027-05-0%dT15:00:00Z" % (3 - n), "Reason number %d" % (3 - n)
        now = m.cancel_promise(now, rows[n][0], reason, at)
        want["promises"][n]["status"] = "cancelled"
        want["promises"][n]["history"].append({"at": at, "event": "cancelled", "reason": reason})
        assert now == want
        assert list(m.open_promises(now)) == want["promises"][:n]
