"""Broker confirmations: generate a test file, load a file, and match it against bookings.

In production the broker sends a confirmation for every execution. This project has no real
confirmation feed, so `generate()` builds one from the booked trades and plants known errors in
it. Matching then has to find every planted error and nothing else, which makes it testable.
"""
from __future__ import annotations

import csv
from datetime import date

import db
import lifecycle

FIELDS = ["confirm_id", "trade_id", "symbol", "side", "qty", "price", "trade_date", "settle_date"]

# Brokers often round prices on confirmations. Differences smaller than this are not breaks.
PRICE_TOLERANCE = 0.0001


# ---- generating a test file ------------------------------------------------------------------

def generate(conn, path: str, inject: bool = True) -> list[str]:
    """Write a confirmation CSV for every booked trade. Returns a list of what was planted.

    With inject=True, up to four errors are planted, each on a different trade, in this order:
    a wrong price, a short quantity, a missing confirmation and a duplicate confirmation.
    """
    trades = [dict(r) for r in conn.execute("SELECT * FROM trades ORDER BY trade_date, trade_id")]
    rows, planted = [], []
    plan = ["price", "qty", "missing", "duplicate"] if inject else []
    for i, t in enumerate(trades):
        row = {
            "confirm_id": f"C-{i + 1:04d}", "trade_id": t["trade_id"], "symbol": t["symbol"],
            "side": t["side"], "qty": t["qty"], "price": round(t["price"], 4),
            "trade_date": t["trade_date"], "settle_date": t["settle_date"],
        }
        error = plan[i] if i < len(plan) else None
        if error == "price":
            row["price"] = round(t["price"] + 0.25, 4)
            planted.append(f"{t['trade_id']}: price off by $0.25")
        elif error == "qty":
            row["qty"] = t["qty"] - 1
            planted.append(f"{t['trade_id']}: quantity short by 1")
        elif error == "missing":
            planted.append(f"{t['trade_id']}: no confirmation sent")
            continue
        rows.append(row)
        if error == "duplicate":
            rows.append({**row, "confirm_id": f"C-{i + 1:04d}-DUP"})
            planted.append(f"{t['trade_id']}: confirmation sent twice")
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    return planted


# ---- loading ---------------------------------------------------------------------------------

def load(conn, path: str) -> int:
    """Store each confirmation once (keyed by confirm_id). Returns how many were new."""
    new = 0
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            if conn.execute("SELECT 1 FROM confirms WHERE confirm_id = ?", (r["confirm_id"],)).fetchone():
                continue
            conn.execute(
                """INSERT INTO confirms (confirm_id, trade_id, symbol, side, qty, price, trade_date,
                   settle_date, source_file, received_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (r["confirm_id"], r["trade_id"] or None, r["symbol"], r["side"], float(r["qty"]),
                 float(r["price"]), r["trade_date"], r["settle_date"], path, db.now()),
            )
            new += 1
    conn.commit()
    return new


# ---- matching --------------------------------------------------------------------------------

def compare(trade: dict, confirm: dict) -> list[tuple[str, str]]:
    """Every field that disagrees, as (reason, detail). Empty means the confirm matches."""
    breaks = []
    if confirm["symbol"] != trade["symbol"]:
        breaks.append(("SYMBOL_MISMATCH", f"ours {trade['symbol']}, broker {confirm['symbol']}"))
    if confirm["side"] != trade["side"]:
        breaks.append(("SIDE_MISMATCH", f"ours {trade['side']}, broker {confirm['side']}"))
    if abs(confirm["qty"] - trade["qty"]) > 1e-9:
        breaks.append(("QTY_MISMATCH", f"ours {trade['qty']:g}, broker {confirm['qty']:g}"))
    if abs(confirm["price"] - trade["price"]) > PRICE_TOLERANCE:
        breaks.append(("PRICE_MISMATCH", f"ours {trade['price']:.4f}, broker {confirm['price']:.4f}"))
    if confirm["trade_date"] != trade["trade_date"]:
        breaks.append(("TRADE_DATE_MISMATCH", f"ours {trade['trade_date']}, broker {confirm['trade_date']}"))
    if confirm["settle_date"] != trade["settle_date"]:
        breaks.append(("SETTLE_DATE_MISMATCH", f"ours {trade['settle_date']}, broker {confirm['settle_date']}"))
    return breaks


def open_exception(conn, trade_id, confirm_id, reason, detail) -> bool:
    """Add to the queue unless the same break is already open. Returns True if added."""
    exists = conn.execute(
        """SELECT 1 FROM exceptions WHERE COALESCE(trade_id,'') = COALESCE(?, '')
           AND COALESCE(confirm_id,'') = COALESCE(?, '') AND reason = ?""",
        (trade_id, confirm_id, reason),
    ).fetchone()
    if exists:
        return False
    conn.execute(
        "INSERT INTO exceptions (trade_id, confirm_id, reason, detail, opened_at) VALUES (?,?,?,?,?)",
        (trade_id, confirm_id, reason, detail, db.now()),
    )
    conn.commit()
    return True


def match(conn) -> dict:
    """Match every unfinished trade against its confirmations and route breaks to the queue."""
    summary = {"matched": 0, "exceptions": 0, "waiting": 0}
    trades = [dict(r) for r in conn.execute(
        "SELECT * FROM trades WHERE status IN (?, ?) ORDER BY trade_id", (lifecycle.BOOKED, lifecycle.CONFIRMED))]
    for t in trades:
        confirms = [dict(r) for r in conn.execute(
            "SELECT * FROM confirms WHERE trade_id = ? ORDER BY confirm_id", (t["trade_id"],))]

        if not confirms:
            summary["waiting"] += 1
            continue

        if t["status"] == lifecycle.BOOKED:
            db.set_status(conn, t["trade_id"], lifecycle.CONFIRMED, f"confirm {confirms[0]['confirm_id']} received")

        if len(confirms) > 1:
            ids = ", ".join(c["confirm_id"] for c in confirms)
            open_exception(conn, t["trade_id"], confirms[-1]["confirm_id"], "DUPLICATE_CONFIRM",
                           f"{len(confirms)} confirms for one trade: {ids}")
            db.set_status(conn, t["trade_id"], lifecycle.EXCEPTION, "duplicate confirmation")
            summary["exceptions"] += 1
            continue

        breaks = compare(t, confirms[0])
        if breaks:
            for reason, detail in breaks:
                open_exception(conn, t["trade_id"], confirms[0]["confirm_id"], reason, detail)
            db.set_status(conn, t["trade_id"], lifecycle.EXCEPTION, "; ".join(r for r, _ in breaks))
            summary["exceptions"] += 1
        else:
            db.set_status(conn, t["trade_id"], lifecycle.MATCHED, f"matched confirm {confirms[0]['confirm_id']}")
            summary["matched"] += 1

    # Confirms that point at no trade of ours: the broker thinks we traded and we don't.
    for c in conn.execute(
            "SELECT * FROM confirms WHERE trade_id IS NULL OR trade_id NOT IN (SELECT trade_id FROM trades)"):
        if open_exception(conn, c["trade_id"], c["confirm_id"], "UNKNOWN_TRADE",
                          f"broker confirm for {c['side']} {c['qty']:g} {c['symbol']} matches no booking"):
            summary["exceptions"] += 1
    return summary


def flag_missing(conn, as_of: str) -> int:
    """Trades still unconfirmed on or after their settlement date become NO_CONFIRM breaks."""
    flagged = 0
    for t in conn.execute("SELECT * FROM trades WHERE status = ? AND settle_date <= ?",
                          (lifecycle.BOOKED, as_of)).fetchall():
        if open_exception(conn, t["trade_id"], None, "NO_CONFIRM",
                          f"no confirmation received by settlement date {t['settle_date']}"):
            db.set_status(conn, t["trade_id"], lifecycle.EXCEPTION, "no confirmation by settlement date")
            flagged += 1
    return flagged


def resolve(conn, exception_id: int, note: str) -> str:
    """Close a break. When a trade has no open breaks left, it moves back to MATCHED."""
    row = conn.execute("SELECT * FROM exceptions WHERE id = ?", (exception_id,)).fetchone()
    if row is None:
        raise KeyError(f"no exception {exception_id}")
    if row["resolved_at"]:
        return f"exception {exception_id} was already resolved"
    conn.execute("UPDATE exceptions SET resolved_at = ?, resolution = ? WHERE id = ?",
                 (db.now(), note, exception_id))
    conn.commit()
    tid = row["trade_id"]
    if tid:
        still_open = conn.execute(
            "SELECT COUNT(*) FROM exceptions WHERE trade_id = ? AND resolved_at IS NULL", (tid,)).fetchone()[0]
        status = conn.execute("SELECT status FROM trades WHERE trade_id = ?", (tid,)).fetchone()
        if still_open == 0 and status and status["status"] == lifecycle.EXCEPTION:
            db.set_status(conn, tid, lifecycle.MATCHED, f"resolved: {note}")
            return f"exception {exception_id} resolved; {tid} is now MATCHED"
    return f"exception {exception_id} resolved"
