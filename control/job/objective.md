OBJECTIVE W-0001: cancel a promise without losing its history

All data is invented. Nothing here is a real promise or a real person.

DATA
A book is a dict with exactly one key, "promises", whose value is a list of promises.
A promise is a dict with exactly these keys:
  "id"       a string, unique within the book
  "text"     a string
  "due"      a string holding a date
  "status"   the string "open" or the string "cancelled"
  "history"  a list of events, oldest first
An event is a dict with exactly these keys:
  "at"       a string holding a date and time
  "event"    the string "made" or the string "cancelled"
  "reason"   a string; for a "made" event it is the empty string
The arguments promise_id, reason and at are strings.

CLAUSES
C1  open_promises(book) returns a list of the promises in the book whose status is "open", in book order.
C2  cancel_promise(book, promise_id, reason, at) returns a new book. The book passed in is not changed in any way.
C3  In the new book the named promise is still present, in the same position, and its status is "cancelled".
C4  In the new book the named promise's "id", "text" and "due" are unchanged, and every event that was already in its history is unchanged and in the same order.
C5  In the new book exactly one event, {"at": at, "event": "cancelled", "reason": reason}, has been added at the end of the named promise's history.
C6  In the new book every other promise is equal to what it was.
C7  cancel_promise raises KeyError if no promise has that id. It raises ValueError if the named promise is already cancelled, or if reason is empty or contains only spaces. If more than one of these applies, any one of these errors is acceptable. When it raises, nothing is changed.
C8  history(book, promise_id) returns the list of events of that promise, oldest first, whether the promise is open or cancelled. It raises KeyError if no promise has that id.
C9  No promise's history is ever removed or shortened, for any promise id. The file treats every promise id in the same way.
