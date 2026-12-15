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
    import confirms, settle
    path = os.path.join(tempfile.mkdtemp(), "c.csv")
    confirms.generate(conn, path, inject=False)
    confirms.load(conn, path); confirms.match(conn)
    settle.run(conn, "2026-12-10")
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


# ---- confirmation matching and exceptions ---------------------------------------------------

import confirms


def booked_env(extra_trades=0):
    conn, src = env()
    tracker.book(conn, tracker.load_fills(src))
    for i in range(extra_trades):   # more clean trades, so some confirms match
        db.book_trade(conn, {"trade_id": f"2026-12-10-X{i}-buy", "symbol": f"X{i}", "side": "buy",
                             "qty": 10, "price": 50.123456, "trade_date": "2026-12-10",
                             "settle_date": "2026-12-11"})
    return conn


def test_every_planted_error_is_caught_and_clean_trades_match():
    conn = booked_env(extra_trades=2)              # 5 trades: 4 get planted errors, 1 stays clean
    path = os.path.join(tempfile.mkdtemp(), "confirms.csv")
    planted = confirms.generate(conn, path)
    assert len(planted) == 4
    confirms.load(conn, path)
    summary = confirms.match(conn)
    confirms.flag_missing(conn, "2026-12-11")      # by settlement date, the missing confirm is a break
    reasons = sorted(r["reason"] for r in conn.execute("SELECT reason FROM exceptions"))
    assert reasons == ["DUPLICATE_CONFIRM", "NO_CONFIRM", "PRICE_MISMATCH", "QTY_MISMATCH"]
    assert summary["matched"] == 1                 # the one trade with no planted error
    assert conn.execute("SELECT COUNT(*) FROM trades WHERE status='EXCEPTION'").fetchone()[0] == 4


def test_price_rounding_on_confirm_is_not_a_break():
    conn = booked_env()
    path = os.path.join(tempfile.mkdtemp(), "c.csv")
    confirms.generate(conn, path, inject=False)    # prices rounded to 4 decimals, as brokers send
    confirms.load(conn, path)
    assert confirms.match(conn)["matched"] == 3
    assert conn.execute("SELECT COUNT(*) FROM exceptions").fetchone()[0] == 0


def test_rerunning_the_same_file_changes_nothing():
    conn = booked_env()
    path = os.path.join(tempfile.mkdtemp(), "c.csv")
    confirms.generate(conn, path)
    confirms.load(conn, path); confirms.match(conn)
    before = conn.execute("SELECT COUNT(*) FROM exceptions").fetchone()[0]
    assert confirms.load(conn, path) == 0
    confirms.match(conn)
    assert conn.execute("SELECT COUNT(*) FROM exceptions").fetchone()[0] == before


def test_confirm_for_a_trade_we_never_made_is_flagged():
    conn = booked_env()
    path = os.path.join(tempfile.mkdtemp(), "c.csv")
    with open(path, "w") as f:
        f.write("confirm_id,trade_id,symbol,side,qty,price,trade_date,settle_date\n"
                "C-9999,2026-12-10-ZZZ-buy,ZZZ,buy,5,10.0,2026-12-10,2026-12-11\n")
    confirms.load(conn, path)
    confirms.match(conn)
    row = conn.execute("SELECT reason, trade_id FROM exceptions").fetchone()
    assert tuple(row) == ("UNKNOWN_TRADE", "2026-12-10-ZZZ-buy")


def test_resolving_the_last_break_moves_trade_to_matched():
    conn = booked_env()
    path = os.path.join(tempfile.mkdtemp(), "c.csv")
    confirms.generate(conn, path)
    confirms.load(conn, path); confirms.match(conn)
    ex = conn.execute("SELECT id, trade_id FROM exceptions WHERE reason='PRICE_MISMATCH'").fetchone()
    msg = confirms.resolve(conn, ex["id"], "broker sent corrected confirm")
    assert "MATCHED" in msg
    assert conn.execute("SELECT status FROM trades WHERE trade_id=?", (ex["trade_id"],)).fetchone()[0] == "MATCHED"


# ---- settlement and end-of-day report --------------------------------------------------------

import settle


def matched_env(inject):
    conn = booked_env()
    path = os.path.join(tempfile.mkdtemp(), "c.csv")
    confirms.generate(conn, path, inject=inject)
    confirms.load(conn, path); confirms.match(conn)
    return conn


def status_of(conn, tid):
    return conn.execute("SELECT status FROM trades WHERE trade_id=?", (tid,)).fetchone()[0]


def test_matched_trades_settle_only_when_due():
    conn = matched_env(inject=False)
    r = settle.run(conn, "2026-12-10")      # Dec 9 trades are due; the Dec 10 sale is not
    assert r == {"settled": 2, "settled_late": 0, "failed": 0}
    assert status_of(conn, "2026-12-10-QQQ-sell") == "MATCHED"


def test_open_break_on_settlement_date_fails_then_settles_late_once_resolved():
    conn = matched_env(inject=True)         # QQQ buy has a price break
    settle.run(conn, "2026-12-10")
    assert status_of(conn, "2026-12-09-QQQ-buy") == "FAILED"
    ex = conn.execute("SELECT id FROM exceptions WHERE trade_id='2026-12-09-QQQ-buy'").fetchone()[0]
    confirms.resolve(conn, ex, "broker corrected price")
    r = settle.run(conn, "2026-12-11")
    assert r["settled_late"] >= 1 and status_of(conn, "2026-12-09-QQQ-buy") == "SETTLED"


def test_eod_report_shows_fails_and_next_day_cash():
    conn = matched_env(inject=True)
    settle.run(conn, "2026-12-10")
    text = settle.report(conn, "2026-12-10")
    for section in ("Trades by status", "Settling next business day (2026-12-11)",
                    "Open exceptions", "Failed settlements"):
        assert section in text, section
    assert "2026-12-10-QQQ-sell" in text and "net cash" in text


# ---- F-1: a sale cannot settle before the shares it delivers ------------------------------

def f1_env():
    """Buy 10 ABC on Mon (settles Tue), sell 10 ABC on Tue (settles Wed). Buy's confirm goes missing."""
    conn = fresh_lifecycle()
    for tid, side, td, sd in (("BUY", "buy", "2026-12-14", "2026-12-15"), ("SELL", "sell", "2026-12-15", "2026-12-16")):
        db.book_trade(conn, {"trade_id": tid, "symbol": "ABC", "side": side, "qty": 10, "price": 5.0,
                             "trade_date": td, "settle_date": sd})
    path = os.path.join(tempfile.mkdtemp(), "c.csv")
    with open(path, "w") as f:
        f.write("confirm_id,trade_id,symbol,side,qty,price,trade_date,settle_date\n"
                "C-2,SELL,ABC,sell,10,5.0,2026-12-15,2026-12-16\n")   # no confirm for the buy
    confirms.load(conn, path); confirms.match(conn)
    confirms.flag_missing(conn, "2026-12-15")
    return conn, path


def fresh_lifecycle():
    return db.connect(os.path.join(tempfile.mkdtemp(), "l.db"))


def test_sale_fails_when_its_purchase_has_not_settled():
    conn, _ = f1_env()
    settle.run(conn, "2026-12-16")
    assert status_of(conn, "BUY") == "FAILED" and status_of(conn, "SELL") == "FAILED"
    reasons = [r[0] for r in conn.execute("SELECT reason FROM exceptions WHERE trade_id='SELL'")]
    assert reasons == ["UNSETTLED_POSITION"]


def test_sale_settles_late_once_its_purchase_settles():
    conn, path = f1_env()
    settle.run(conn, "2026-12-16")
    ex = conn.execute("SELECT id FROM exceptions WHERE trade_id='BUY'").fetchone()[0]
    confirms.resolve(conn, ex, "broker sent the missing confirm")
    r = settle.run(conn, "2026-12-17")
    assert status_of(conn, "BUY") == "SETTLED" and status_of(conn, "SELL") == "SETTLED"
    assert r["settled_late"] == 2
    assert conn.execute("SELECT COUNT(*) FROM exceptions WHERE resolved_at IS NULL").fetchone()[0] == 0


def test_same_day_buy_covers_same_day_sale():
    conn = fresh_lifecycle()
    for tid, side in (("S", "sell"), ("B", "buy")):     # booked sell-first on purpose
        db.book_trade(conn, {"trade_id": tid, "symbol": "XYZ", "side": side, "qty": 5, "price": 1.0,
                             "trade_date": "2026-12-14", "settle_date": "2026-12-15"})
        db.set_status(conn, tid, "CONFIRMED", "t"); db.set_status(conn, tid, "MATCHED", "t")
    settle.run(conn, "2026-12-15")
    assert status_of(conn, "B") == "SETTLED" and status_of(conn, "S") == "SETTLED"


def test_newer_purchase_covers_older_failed_sale_in_same_run():
    """F-2: a sale that failed for lack of shares settles as soon as any purchase covers it."""
    conn = fresh_lifecycle()
    rows = (("OLD-BUY", "buy", "2026-12-09", "2026-12-10", "EXCEPTION"),
            ("SELL", "sell", "2026-12-11", "2026-12-14", "MATCHED"),
            ("NEW-BUY", "buy", "2026-12-14", "2026-12-15", "MATCHED"))
    for tid, side, td, sd, final in rows:
        db.book_trade(conn, {"trade_id": tid, "symbol": "SPY", "side": side, "qty": 13, "price": 1.0,
                             "trade_date": td, "settle_date": sd})
        if final == "MATCHED":
            db.set_status(conn, tid, "CONFIRMED", "t"); db.set_status(conn, tid, "MATCHED", "t")
        else:
            db.set_status(conn, tid, "EXCEPTION", "t")
            confirms.open_exception(conn, tid, None, "QTY_MISMATCH", "planted")
    settle.run(conn, "2026-12-14")
    assert status_of(conn, "SELL") == "FAILED"            # nothing settled to deliver yet
    settle.run(conn, "2026-12-15")                       # NEW-BUY settles and covers it
    assert status_of(conn, "NEW-BUY") == "SETTLED" and status_of(conn, "SELL") == "SETTLED"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
