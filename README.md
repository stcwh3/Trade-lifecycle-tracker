# trade-lifecycle-tracker

Follows each executed trade from fill to settlement: **booked → confirmed → matched → settled**,
with breaks routed to an exceptions queue. Trades come from the fills recorded by
[tradeops](https://github.com/stcwh3/tradeops); this project reads that database read-only.

## Status (as of 2026-12-11)

| Area | State |
|---|---|
| Book filled trades from tradeops | **Done**, covered by tests |
| T+1 settlement dates on the US settlement calendar | **Done**, covered by tests |
| Trade-date vs settlement-date positions | **Done** |
| Lifecycle state machine with audit history | **Done** |
| Broker confirmation matching and exceptions queue | **Done**, covered by tests |
| Settlement run and fails | **Done**, covered by tests |
| End-of-day post-trade report | **Done** |

Checked against real and deliberately broken data in [VALIDATION.md](VALIDATION.md): 9 checks passed; 3
findings: 2 fixed, 1 open. Incidents: none so far ([INCIDENTS.md](INCIDENTS.md)).

## Known gaps

- **A wrong settlement can't yet be corrected** (finding F-3). A sale settled before the F-1 fix left
  the settled TLT position short; planned: an audited adjustment booking.
- **Broker confirmations are simulated.** There is no real confirmation feed for a paper account, so
  test files are generated from the bookings with known errors planted.

## Example: matching a broker file against real bookings

```
Planted errors (4):
  2026-12-09-QQQ-buy: price off by $0.25
  2026-12-09-SPY-buy: quantity short by 1
  2026-12-09-TLT-buy: no confirmation sent
  2026-12-10-IWM-buy: confirmation sent twice
Loaded 5 new confirms. Matched 1, sent 4 to exceptions, 0 still waiting.

Open exceptions: 4
  #1   PRICE_MISMATCH       2026-12-09-QQQ-buy     ours 650.6187, broker 650.8687
  #2   QTY_MISMATCH         2026-12-09-SPY-buy     ours 13, broker 12
  #3   DUPLICATE_CONFIRM    2026-12-10-IWM-buy     2 confirms for one trade: C-0004, C-0004-DUP
  #4   NO_CONFIRM           2026-12-09-TLT-buy     no confirmation received by settlement date 2026-12-10
```

## Example: end-of-day report

```
END-OF-DAY POST-TRADE REPORT  as of 2026-12-11

Trades by status
  BOOKED     2
  FAILED     3
  SETTLED    2

Settling next business day (2026-12-14)
  2026-12-11-DIA-buy       buy      20 DIA      -9,829.60   <-- awaiting broker confirmation
  2026-12-11-SPY-sell      sell     13 SPY       9,140.82   <-- awaiting broker confirmation
  net cash                                        -688.78

Open exceptions (oldest first)
  #2   QTY_MISMATCH         2026-12-09-SPY-buy       age 1d
  #3   DUPLICATE_CONFIRM    2026-12-10-IWM-buy       age 1d
  #4   NO_CONFIRM           2026-12-09-TLT-buy       age 1d

Failed settlements
  2026-12-09-SPY-buy       due 2026-12-10, 1d late, 1 open break(s)
  2026-12-09-TLT-buy       due 2026-12-10, 1d late, 1 open break(s)
  2026-12-10-IWM-buy       due 2026-12-11, 0d late, 1 open break(s)
```

The Friday trades settle Monday, not Saturday: T+1 counts settlement business days only.

## Quick start (macOS, Python 3.9+)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip3 install -r requirements.txt

python3 test_tracker.py          # offline tests
python3 tracker.py book          # book new fills from ../tradeops/tradeops.db
python3 tracker.py positions     # trade-date vs settled positions as of today

python3 tracker.py make-confirms confirms.csv   # test broker file with 4 planted errors
python3 tracker.py confirm confirms.csv         # load and match it
python3 tracker.py exceptions                   # open breaks
python3 tracker.py resolve 1 "broker corrected price"
python3 tracker.py settle                       # settle what is due; fail what cannot settle
python3 tracker.py eod                          # end-of-day post-trade report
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
- **Matching is tested with planted errors.** There is no real broker confirmation feed, so
  `make-confirms` builds one from the bookings and plants four known breaks: a wrong price, a short
  quantity, a missing confirmation and a duplicate. Matching must catch all four and nothing else.
- **Rounding is not a break.** Brokers often send prices to 4 decimals; differences under $0.0001
  are accepted, so the queue holds only real breaks.
- **Every break gets a reason code** (`PRICE_MISMATCH`, `QTY_MISMATCH`, `NO_CONFIRM`,
  `DUPLICATE_CONFIRM`, `UNKNOWN_TRADE`, ...). A missing confirmation only becomes a break once the
  settlement date arrives. Resolving a trade's last break moves it back into the flow as `MATCHED`.
- **An open break stops settlement.** On the settlement date, a matched trade settles; a trade with
  a break still open becomes `FAILED`, and settles late once its breaks are resolved. The
  end-of-day report ages every open break and every fail in days, the way an ops desk tracks them.
- **A sale can't settle before the shares it delivers.** Settlement checks that settled buys cover
  each sale; if not, the sale fails with an `UNSETTLED_POSITION` break and settles late once the
  purchase does. This stops one failed trade from silently passing through to the next (finding F-1).
- **Two views of a position.** Trade-date shows everything done; settlement-date shows what has
  actually settled. The gap is what's still in flight, along with the cash that will move.
