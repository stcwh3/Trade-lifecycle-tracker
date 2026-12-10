"""SQLite helpers. All state changes go through set_status(), which enforces the state machine."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import lifecycle

SCHEMA = Path(__file__).with_name("schema.sql")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA.read_text())
    return conn


def connect_readonly(path: str) -> sqlite3.Connection:
    """Open another project's database without any chance of writing to it."""
    if not Path(path).exists():
        raise FileNotFoundError(f"source database not found: {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def book_trade(conn, t: dict) -> bool:
    """Insert a trade as BOOKED. Returns False if it was already booked (re-runs are safe)."""
    if conn.execute("SELECT 1 FROM trades WHERE trade_id = ?", (t["trade_id"],)).fetchone():
        return False
    ts = now()
    conn.execute(
        """INSERT INTO trades (trade_id, symbol, side, qty, price, gross_amount, trade_date,
           settle_date, status, booked_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (t["trade_id"], t["symbol"], t["side"], t["qty"], t["price"], round(t["qty"] * t["price"], 2),
         t["trade_date"], t["settle_date"], lifecycle.BOOKED, ts, ts),
    )
    conn.execute(
        "INSERT INTO status_history (trade_id, from_status, to_status, ts, reason) VALUES (?,?,?,?,?)",
        (t["trade_id"], None, lifecycle.BOOKED, ts, "booked from tradeops fill"),
    )
    conn.commit()
    return True


def set_status(conn, trade_id: str, new: str, reason: str) -> None:
    row = conn.execute("SELECT status FROM trades WHERE trade_id = ?", (trade_id,)).fetchone()
    if row is None:
        raise KeyError(f"unknown trade {trade_id}")
    lifecycle.check(row["status"], new)
    ts = now()
    conn.execute("UPDATE trades SET status = ?, updated_at = ? WHERE trade_id = ?", (new, ts, trade_id))
    conn.execute(
        "INSERT INTO status_history (trade_id, from_status, to_status, ts, reason) VALUES (?,?,?,?,?)",
        (trade_id, row["status"], new, ts, reason),
    )
    conn.commit()
