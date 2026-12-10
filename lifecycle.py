"""The trade lifecycle as a state machine.

Every trade moves through these states. Only the transitions listed are allowed, and every
transition is written to `status_history` with a timestamp and reason, so a trade's full path
can always be reconstructed.

    BOOKED -> CONFIRMED -> MATCHED -> SETTLED
                  |           |
                  v           v
              EXCEPTION   FAILED      (both can be RESOLVED back into the flow)
"""
from __future__ import annotations

BOOKED, CONFIRMED, MATCHED, SETTLED = "BOOKED", "CONFIRMED", "MATCHED", "SETTLED"
EXCEPTION, FAILED = "EXCEPTION", "FAILED"

ALLOWED = {
    BOOKED: {CONFIRMED, EXCEPTION},
    CONFIRMED: {MATCHED, EXCEPTION},
    EXCEPTION: {CONFIRMED, MATCHED},   # after a person resolves the break
    MATCHED: {SETTLED, FAILED},
    FAILED: {SETTLED},                 # settles late
    SETTLED: set(),                    # final
}


class InvalidTransition(Exception):
    pass


def check(current: str, new: str) -> None:
    if new not in ALLOWED.get(current, set()):
        raise InvalidTransition(f"{current} -> {new} is not allowed")
