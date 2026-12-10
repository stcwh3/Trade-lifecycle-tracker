"""Settlement-date arithmetic.

A trade settles a fixed number of *settlement business days* after its trade date. Weekends and
settlement holidays are skipped. Settlement holidays are not the same as stock-market holidays:
on Columbus Day and Veterans Day the market trades but US settlement does not happen, so a
trade on the Friday before Columbus Day settles on Tuesday.

The holiday list lives in a CSV so it can be checked and updated without touching code.
"""
from __future__ import annotations

import csv
from datetime import date, timedelta
from functools import lru_cache


@lru_cache(maxsize=None)
def load_holidays(path: str) -> frozenset[date]:
    with open(path, newline="") as f:
        return frozenset(date.fromisoformat(row["date"]) for row in csv.DictReader(f))


def is_settlement_day(d: date, holidays: frozenset[date]) -> bool:
    return d.weekday() < 5 and d not in holidays


def settlement_date(trade_date: date, lag: int, holidays: frozenset[date]) -> date:
    """Move forward `lag` settlement business days from the trade date."""
    d, moved = trade_date, 0
    while moved < lag:
        d += timedelta(days=1)
        if is_settlement_day(d, holidays):
            moved += 1
    return d
