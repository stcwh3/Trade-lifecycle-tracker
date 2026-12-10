"""Offline tests: python3 test_tracker.py   (or python3 -m pytest -q)."""
import os
import sqlite3
import tempfile
from datetime import date

import config
import db
import lifecycle
import settlement
import tracker

H = settlement.load_holidays(os.path.join(os.path.dirname(os.path.abspath(__file__)), config.HOLIDAYS_FILE))


def sd(y, m, d):
    return settlement.settlement_date(date(y, m, d), 1, H)


# ---- settlement dates ----------------------------------------------------------------------

def test_weekday_settles_next_day():
    assert sd(2026, 12, 9) == date(2026, 12, 10)       # Wed -> Thu


def test_friday_settles_monday():
    assert sd(2026, 12, 11) == date(2026, 12, 14)      # Fri -> Mon


def test_christmas_is_skipped():
    assert sd(2026, 12, 24) == date(2026, 12, 28)      # Thu -> (Fri 25 holiday, weekend) -> Mon


def test_columbus_day_market_open_but_no_settlement():
    assert sd(2026, 10, 9) == date(2026, 10, 13)       # Fri -> (Mon 12 Columbus Day) -> Tue
    assert sd(2026, 10, 12) == date(2026, 10, 13)      # a trade ON Columbus Day settles Tue


def test_year_end_rolls_into_new_year():
    assert sd(2026, 12, 31) == date(2027, 1, 4)        # Thu -> (Fri Jan 1 holiday, weekend) -> Mon


# ---- state machine -------------------------------------------------------------------------

def test_happy_path_is_allowed():
    for a, b in [("BOOKED", "CONFIRMED"), ("CONFIRMED", "MATCHED"), ("MATCHED", "SETTLED")]:
        lifecycle.check(a, b)


def test_cannot_skip_matching_or_reopen_settled():
    for a, b in [("BOOKED", "SETTLED"), ("CONFIRMED", "SETTLED"), ("SETTLED", "BOOKED")]:
        try:
            lifecycle.check(a, b)
            raise AssertionError(f"{a} -> {b} should be rejected")
        except lifecycle.InvalidTransition:
            pass


# ---- booking from tradeops -----------------------------------------------------------------

def make_tradeops_db(path):
    c = sqlite3.connect(path)
    c.execute("""CREATE TABLE orders (client_order_id TEXT, trade_date TEXT, symbol TEXT, side TEXT,
                 qty INTEGER, status TEXT, filled_qty REAL, filled_avg_price REAL)""")
    c.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?)", [
        ("2026-12-09-SPY-buy", "2026-12-09", "SPY", "buy", 13, "filled", 13, 722.82),
        ("2026-12-09-QQQ-buy", "2026-12-09", "QQQ", "buy", 15, "filled", 15, 650.62),
        ("2026-12-10-QQQ-sell", "2026-12-10", "QQQ", "sell", 15, "filled", 15, 655.00),
        ("2026-12-10-IWM-buy", "2026-12-10", "IWM", "buy", 40, "rejected", 0, None),   # never filled
    ])
    c.commit(); c.close()


def env():
    tmp = tempfile.mkdtemp()
    src = os.path.join(tmp, "tradeops.db")
    make_tradeops_db(src)
    return db.connect(os.path.join(tmp, "lifecycle.db")), db.connect_readonly(src)


def test_books_only_filled_orders_with_settlement_dates():
    conn, src = env()
    seen, new = tracker.book(conn, tracker.load_fills(src))
    assert (seen, new) == (3, 3)
    row = conn.execute("SELECT settle_date, status, gross_amount FROM trades WHERE trade_id='2026-12-09-SPY-buy'").fetchone()
    assert tuple(row) == ("2026-12-10", "BOOKED", round(13 * 722.82, 2))


def test_rebooking_is_idempotent_and_history_recorded():
    conn, src = env()
    tracker.book(conn, tracker.load_fills(src))
    assert tracker.book(conn, tracker.load_fills(src)) == (3, 0)
    assert conn.execute("SELECT COUNT(*) FROM status_history").fetchone()[0] == 3


def test_tradeops_db_is_never_written():
    _, src = env()
    try:
        src.execute("DELETE FROM orders")
        raise AssertionError("read-only connection allowed a write")
    except sqlite3.OperationalError:
        pass


def test_trade_date_vs_settled_positions():
    conn, src = env()
    tracker.book(conn, tracker.load_fills(src))
    pos = {r["symbol"]: r for r in tracker.positions(conn, "2026-12-10")}
    # QQQ: bought Wed (settles Thu), sold Thu (settles Fri). As of Thu: flat by trade date, 15 settled.
    assert pos["QQQ"]["trade_date_qty"] == 0 and pos["QQQ"]["settled_qty"] == 15
    assert pos["QQQ"]["cash_to_settle"] == round(15 * 655.00, 2)   # sale proceeds still in flight
    assert pos["SPY"]["trade_date_qty"] == 13 and pos["SPY"]["settled_qty"] == 13


def test_status_changes_go_through_the_state_machine():
    conn, src = env()
    tracker.book(conn, tracker.load_fills(src))
    db.set_status(conn, "2026-12-09-SPY-buy", "CONFIRMED", "broker confirm received")
    try:
        db.set_status(conn, "2026-12-09-SPY-buy", "SETTLED", "skip ahead")
        raise AssertionError("expected InvalidTransition")
    except lifecycle.InvalidTransition:
        pass
    path = [tuple(r) for r in conn.execute(
        "SELECT from_status, to_status FROM status_history WHERE trade_id='2026-12-09-SPY-buy' ORDER BY id")]
    assert path == [(None, "BOOKED"), ("BOOKED", "CONFIRMED")]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
