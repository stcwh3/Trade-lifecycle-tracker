# Validation log

How the tracker's behavior is checked. Each test states what was expected, what happened, and the
verdict. Unit tests (`python3 test_tracker.py`, 20 tests) cover every rule; the entries below are
the checks against real or deliberately broken data.

| # | Date | Test | Expected | Actual | Verdict |
|---|---|---|---|---|---|
| V-1 | 2026-12-09 | T+1 settlement calendar | Weekends, settlement holidays and year-end skipped; Columbus and Veterans Day are non-settlement days although the market is open | All 5 calendar cases correct | **Pass** |
| V-2 | 2026-12-09 | Book real fills from tradeops | Every filled order booked once, with a settlement date; unfilled orders ignored; tradeops' database never written | 7 of 7 fills booked over 3 days; re-runs add nothing; write attempt refused | **Pass** |
| V-3 | 2026-12-10 | Matching against a broker file with 4 planted errors | Price, quantity, missing and duplicate confirmations all caught; clean trades matched | 4 of 4 caught with the right reason codes; the clean trade matched | **Pass** |
| V-4 | 2026-12-10 | Broker price rounding | Prices rounded to 4 decimals are not breaks | 650.618667 vs 650.6187 accepted | **Pass** |
| V-5 | 2026-12-10 | Resolving a break | Closing a trade's last break returns it to MATCHED | QQQ buy's price break resolved; trade moved to MATCHED, then SETTLED on 2026-12-10 | **Pass** |
| V-6 | 2026-12-11 | Settlement run on real trades | Matched trades settle on their date; trades with open breaks fail; Friday trades settle Monday | 2 settled, 3 failed, Friday's 2 trades due 2026-12-14 | **Pass** |
| V-7 | 2026-12-11 | F-1 fix, replayed on the same real trades | TLT sale held as FAILED (`UNSETTLED_POSITION`) because the TLT purchase it delivers never settled | TLT sale FAILED: "selling 123 TLT but only 0 settled; waiting on purchase" | **Pass** |
| V-8 | 2026-12-14 | F-1 fix on live data | Friday's SPY sale fails with `UNSETTLED_POSITION`, because the SPY purchase it delivers failed on a quantity break | SPY sale FAILED, break #5 `UNSETTLED_POSITION` opened; the DIA purchase settled normally | **Pass** |

---

## V-3: planted errors on real bookings

The broker file was generated from the real bookings of 2026-12-09 and 2026-12-10 with
`python3 tracker.py make-confirms confirms.csv`, then matched with `python3 tracker.py confirm confirms.csv`.

```
Planted errors (4):
  2026-12-09-QQQ-buy: price off by $0.25
  2026-12-09-SPY-buy: quantity short by 1
  2026-12-09-TLT-buy: no confirmation sent
  2026-12-10-IWM-buy: confirmation sent twice

Open exceptions: 4
  #1   PRICE_MISMATCH       2026-12-09-QQQ-buy     ours 650.6187, broker 650.8687
  #2   QTY_MISMATCH         2026-12-09-SPY-buy     ours 13, broker 12
  #3   DUPLICATE_CONFIRM    2026-12-10-IWM-buy     2 confirms for one trade: C-0004, C-0004-DUP
  #4   NO_CONFIRM           2026-12-09-TLT-buy     no confirmation received by settlement date 2026-12-10
```

Every planted error was caught, each with its own reason code, and nothing else was flagged.

## V-6: settlement run, 2026-12-11

| Trade | Settlement date | Result | Why |
|---|---|---|---|
| 2026-12-09-QQQ-buy | 2026-12-10 | SETTLED | Price break resolved before its settlement date |
| 2026-12-10-TLT-sell | 2026-12-11 | SETTLED | Matched cleanly |
| 2026-12-09-SPY-buy | 2026-12-10 | FAILED | Quantity break still open |
| 2026-12-09-TLT-buy | 2026-12-10 | FAILED | No confirmation received |
| 2026-12-10-IWM-buy | 2026-12-11 | FAILED | Duplicate confirmation still open |
| 2026-12-11-DIA-buy, SPY-sell | 2026-12-14 | Awaiting confirmation | Friday trades settle Monday (T+1 business day) |

## Finding F-1: a sale settled while the shares it sold had not (fixed 2026-12-11)

V-6 surfaced a gap. TLT was **bought** on 2026-12-09 and **sold** on 2026-12-10. The purchase
failed (no confirmation), but the sale matched and **settled** on 2026-12-11. In practice, delivering
shares you have not yet received is how one failed settlement causes another down the chain.

**Fix.** Before a sale settles, the settlement run checks that the settled position (settled buys
minus settled sales) covers it. If not, the sale is held as `FAILED` with an `UNSETTLED_POSITION`
break. When the purchase later settles, that break closes automatically and the sale settles late.
Buys are processed before sales on each date, so a purchase settling today can cover a sale settling
today. Three unit tests cover the fail, the late settlement and the same-day case.

**V-7: replaying the same real trades with the fix.** From an empty database: book the 7 real fills,
load the same broker file, resolve the QQQ price break, then run settlement for 2026-12-10 and
2026-12-11:

```
2026-12-10-TLT-sell  FAILED  UNSETTLED_POSITION  selling 123 TLT but only 0 settled; waiting on purchase
```

**History is left as it happened.** In the live database the TLT sale settled on 2026-12-11 under the
old rule, before the fix. Settled is final in the state machine, so that record stays as it was, and
this note explains it. From now on the same situation fails. It will apply next on 2026-12-14: the
Friday SPY sale delivers shares from the SPY purchase that failed on a quantity break.

## V-8: the F-1 fix on live data, 2026-12-14

The first settlement run after the fix, on real trades:

```
Settled 1, settled late 0, failed 1 (as of 2026-12-14).

Open exceptions (oldest first)
  #2   QTY_MISMATCH         2026-12-09-SPY-buy       age 4d
  #3   DUPLICATE_CONFIRM    2026-12-10-IWM-buy       age 4d
  #4   NO_CONFIRM           2026-12-09-TLT-buy       age 4d
  #5   UNSETTLED_POSITION   2026-12-11-SPY-sell      age 0d
```

The SPY sale of 2026-12-11 matched its confirmation cleanly, but the 13 SPY it delivers come from the
purchase of 2026-12-09, which is still failed on its quantity break. Under the old rule this sale would
have settled, as the TLT sale did on 2026-12-11. Under the fix it is held, and the break says why.

**Prediction for 2026-12-15, recorded before the run:**

| Trade | Expected | Why |
|---|---|---|
| 2026-12-14-DIA-sell | SETTLED | The DIA purchase it delivers settled on 2026-12-14 |
| 2026-12-14-IWM-sell | FAILED, `UNSETTLED_POSITION` | The IWM purchase it delivers is failed on a duplicate confirmation |
| 2026-12-14-SPY-buy, TLT-buy | SETTLED | Purchases need no coverage check |

This is a fail chain: one broken purchase holds up every later sale of the same shares until it is resolved.
