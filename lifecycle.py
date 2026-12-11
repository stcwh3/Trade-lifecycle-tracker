"""The trade lifecycle as a state machine.

Every trade moves through these states. Only the transitions listed are allowed, and every
transition is written to `status_history` with a timestamp and reason, so a trade's full path
can always be reconstructed.

    BOOKED -> CONFIRMED -> MATCHED -> SETTLED
       \          |           |          ^
        `-> EXCEPTION ------> FAILED ----'   (settles late once its breaks are resolved)

A break resolved before the settlement date returns the trade to MATCHED. A trade that reaches
its settlement date with a break still open, or matched but not settled, becomes FAILED.
"""
from __future__ import annotations

BOOKED, CONFIRMED, MATCHED, SETTLED = "BOOKED", "CONFIRMED", "MATCHED", "SETTLED"
EXCEPTION, FAILED = "EXCEPTION", "FAILED"

ALLOWED = {
    BOOKED: {CONFIRMED, EXCEPTION},
    CONFIRMED: {MATCHED, EXCEPTION},
    EXCEPTION: {CONFIRMED, MATCHED, FAILED},  # resolved in time, or still open at settlement
    MATCHED: {SETTLED, FAILED},
    FAILED: {SETTLED},                 # settles late
    SETTLED: set(),                    # final
}


class InvalidTransition(Exception):
    pass


def check(current: str, new: str) -> None:
    if new not in ALLOWED.get(current, set()):
        raise InvalidTransition(f"{current} -> {new} is not allowed")
