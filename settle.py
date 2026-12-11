"""Settlement run and end-of-day post-trade report."""
from __future__ import annotations

from datetime import date, datetime

import config
import db
import lifecycle
import settlement


def open_breaks(conn, trade_id: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM exceptions WHERE trade_id = ? AND resolved_at IS NULL", (trade_id,)
    ).fetchone()[0]


def run(conn, as_of: str) -> dict:
    """Settle what can settle on `as_of`; fail what can't.

    - MATCHED, settlement date reached            -> SETTLED
    - FAILED, all breaks now resolved             -> SETTLED (late)
    - EXCEPTION, settlement date reached          -> FAILED (an open break stops settlement)
    """
    out = {"settled": 0, "settled_late": 0, "failed": 0}
    due = conn.execute("SELECT trade_id, status FROM trades WHERE settle_date <= ? AND status IN (?,?,?)",
                       (as_of, lifecycle.MATCHED, lifecycle.EXCEPTION, lifecycle.FAILED)).fetchall()
    for t in due:
        tid, status = t["trade_id"], t["status"]
        if status == lifecycle.MATCHED:
            db.set_status(conn, tid, lifecycle.SETTLED, f"settled on {as_of}")
            out["settled"] += 1
        elif status == lifecycle.EXCEPTION:
            db.set_status(conn, tid, lifecycle.FAILED, f"open break on settlement date {as_of}")
            out["failed"] += 1
        elif status == lifecycle.FAILED and open_breaks(conn, tid) == 0:
            db.set_status(conn, tid, lifecycle.SETTLED, f"settled late on {as_of}")
            out["settled_late"] += 1
    return out


def _days_between(start_iso: str, end_iso: str) -> int:
    start = datetime.fromisoformat(start_iso[:10]).date()
    return (date.fromisoformat(end_iso) - start).days


def report(conn, as_of: str) -> str:
    holidays = settlement.load_holidays(config.HOLIDAYS_FILE)
    next_day = settlement.settlement_date(date.fromisoformat(as_of), 1, holidays).isoformat()
    lines = [f"END-OF-DAY POST-TRADE REPORT  as of {as_of}", ""]

    lines.append("Trades by status")
    for r in conn.execute("SELECT status, COUNT(*) n FROM trades GROUP BY status ORDER BY status"):
        lines.append(f"  {r['status']:<10} {r['n']}")

    lines += ["", f"Settling next business day ({next_day})"]
    rows = conn.execute(
        """SELECT trade_id, side, qty, symbol, gross_amount, status FROM trades
           WHERE settle_date = ? ORDER BY trade_id""", (next_day,)).fetchall()
    net = 0.0
    for r in rows:
        cash = r["gross_amount"] if r["side"] == "sell" else -r["gross_amount"]
        net += cash
        flag = {lifecycle.MATCHED: "",
                lifecycle.BOOKED: "   <-- awaiting broker confirmation",
                lifecycle.CONFIRMED: "   <-- confirmed, not yet matched",
                lifecycle.EXCEPTION: "   <-- open break: will fail unless resolved"}.get(r["status"], f"   <-- {r['status']}")
        lines.append(f"  {r['trade_id']:<24} {r['side']:<4} {r['qty']:>6g} {r['symbol']:<5} {cash:>12,.2f}{flag}")
    lines.append(f"  {'net cash':<24} {'':>17} {net:>12,.2f}" if rows else "  none")

    lines += ["", "Open exceptions (oldest first)"]
    rows = conn.execute("""SELECT id, trade_id, reason, opened_at FROM exceptions
                           WHERE resolved_at IS NULL ORDER BY opened_at, id""").fetchall()
    for r in rows:
        lines.append(f"  #{r['id']:<3} {r['reason']:<20} {r['trade_id'] or '(no trade)':<24} "
                     f"age {_days_between(r['opened_at'], as_of)}d")
    if not rows:
        lines.append("  none")

    lines += ["", "Failed settlements"]
    rows = conn.execute("SELECT trade_id, symbol, settle_date FROM trades WHERE status = ? ORDER BY settle_date",
                        (lifecycle.FAILED,)).fetchall()
    for r in rows:
        lines.append(f"  {r['trade_id']:<24} due {r['settle_date']}, {_days_between(r['settle_date'], as_of)}d late, "
                     f"{open_breaks(conn, r['trade_id'])} open break(s)")
    if not rows:
        lines.append("  none")
    return "\n".join(lines)
