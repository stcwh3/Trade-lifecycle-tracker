# trade-lifecycle-tracker

Follows each executed trade from fill to settlement: **booked → confirmed → matched → settled**,
with breaks routed to an exceptions queue. Trades come from the fills recorded by
[tradeops](https://github.com/stcwh3/tradeops); this project reads that database read-only.

## Status (as of 2026-12-09)

| Area | State |
|---|---|
| Book filled trades from tradeops | **Done**, covered by tests |
| T+1 settlement dates on the US settlement calendar | **Done**, covered by tests |
| Trade-date vs settlement-date positions | **Done** |
| Lifecycle state machine with audit history | **Done** |
| Broker confirmation matching and exceptions queue | Planned |
| End-of-day post-trade report | Planned |

## Quick start (macOS, Python 3.9+)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip3 install -r requirements.txt

python3 test_tracker.py          # offline tests
python3 tracker.py book          # book new fills from ../tradeops/tradeops.db
python3 tracker.py positions     # trade-date vs settled positions as of today
```

## Design decisions

- **Settlement days are not trading days.** On Columbus Day and Veterans Day the stock market
  trades but DTC does not settle, so a Friday trade before Columbus Day settles on Tuesday. The
  calendar is a CSV (`us_settlement_holidays.csv`) so it can be checked against DTC's published
  holiday schedule without touching code. Good Friday and July 3, 2026 are listed by DTC as
  limited-settlement days and are treated as non-settlement days for equities here.
- **The lifecycle is a state machine.** Only defined transitions are allowed (a trade cannot skip
  matching or reopen after settling), and every change is written to `status_history`.
- **The source system is read-only.** tradeops' database is opened in SQLite read-only mode, and a
  test proves writes are refused.
- **Re-booking is safe.** Trades are keyed by tradeops' order ID; running `book` twice adds nothing.
- **Two views of a position.** Trade-date shows everything done; settlement-date shows what has
  actually settled. The gap is what's still in flight, along with the cash that will move.
