"""Trade lifecycle tracker: books executed tradeops fills and tracks them to settlement.

    python3 tracker.py book                  # book new fills from tradeops, with T+1 settlement dates
    python3 tracker.py positions             # trade-date vs settlement-date positions, as of today
    python3 tracker.py positions --as-of 2026-12-10
"""
from __future__ import annotations

import argparse
from datetime import date

import config
import db
import settlement


def load_fills(tradeops_conn) -> list[dict]:
    """Filled orders from tradeops, in the shape this project books."""
    rows = tradeops_conn.execute(
        """SELECT client_order_id, symbol, side, filled_qty, filled_avg_price, trade_date
           FROM orders WHERE filled_qty > 0 AND filled_avg_price IS NOT NULL
           ORDER BY trade_date, client_order_id"""
    ).fetchall()
    return [
        {"trade_id": r["client_order_id"], "symbol": r["symbol"], "side": r["side"],
         "qty": float(r["filled_qty"]), "price": float(r["filled_avg_price"]), "trade_date": r["trade_date"]}
        for r in rows
    ]


def book(conn, fills: list[dict]) -> tuple[int, int]:
    holidays = settlement.load_holidays(config.HOLIDAYS_FILE)
    new = 0
    for f in fills:
        td = date.fromisoformat(f["trade_date"])
        f["settle_date"] = settlement.settlement_date(td, config.SETTLEMENT_LAG_DAYS, holidays).isoformat()
        new += db.book_trade(conn, f)
    return len(fills), new


def positions(conn, as_of: str) -> list[dict]:
    """Per symbol: shares by trade date (everything done) vs by settlement date (actually settled).

    The gap between the two is what is still in flight. Until confirmation matching exists,
    'settled' means the settlement date has arrived; it will later require status SETTLED.
    """
    rows = conn.execute(
        """SELECT symbol,
                  SUM(CASE side WHEN 'buy' THEN qty ELSE -qty END) AS trade_date_qty,
                  SUM(CASE WHEN settle_date <= ? THEN CASE side WHEN 'buy' THEN qty ELSE -qty END ELSE 0 END)
                      AS settled_qty,
                  SUM(CASE WHEN settle_date > ? THEN
                        CASE side WHEN 'buy' THEN -gross_amount ELSE gross_amount END ELSE 0 END)
                      AS cash_to_settle
           FROM trades GROUP BY symbol ORDER BY symbol""",
        (as_of, as_of),
    ).fetchall()
    return [dict(r) for r in rows]


def print_positions(rows: list[dict], as_of: str) -> None:
    print(f"Positions as of {as_of}\n")
    print(f"{'symbol':<7} {'trade-date':>11} {'settled':>9} {'in flight':>10} {'cash to settle':>15}")
    for r in rows:
        gap = r["trade_date_qty"] - r["settled_qty"]
        print(f"{r['symbol']:<7} {r['trade_date_qty']:>11g} {r['settled_qty']:>9g} {gap:>10g} "
              f"{r['cash_to_settle']:>15,.2f}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("book", help="book new fills from tradeops")
    p = sub.add_parser("positions", help="trade-date vs settlement-date positions")
    p.add_argument("--as-of", default=date.today().isoformat())
    args = ap.parse_args()

    conn = db.connect(config.DB_PATH)
    if args.cmd == "book":
        fills = load_fills(db.connect_readonly(config.TRADEOPS_DB))
        seen, new = book(conn, fills)
        print(f"Read {seen} fills from tradeops: {new} newly booked, {seen - new} already booked.")
        for r in conn.execute("SELECT trade_id, side, qty, symbol, price, trade_date, settle_date FROM trades "
                              "ORDER BY trade_date, trade_id"):
            print(f"  {r['trade_id']:<24} {r['side']:<4} {r['qty']:>6g} {r['symbol']:<5} @ {r['price']:<10.4f} "
                  f"trade {r['trade_date']}  settles {r['settle_date']}")
    elif args.cmd == "positions":
        print_positions(positions(conn, args.as_of), args.as_of)


if __name__ == "__main__":
    main()
