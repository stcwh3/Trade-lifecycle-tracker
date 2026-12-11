-- trade-lifecycle-tracker schema (SQLite). Applied automatically by db.connect().

CREATE TABLE IF NOT EXISTS trades (
    trade_id      TEXT PRIMARY KEY,         -- tradeops client_order_id
    symbol        TEXT NOT NULL,
    side          TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    qty           REAL NOT NULL,
    price         REAL NOT NULL,
    gross_amount  REAL NOT NULL,            -- qty * price; cash out for buys, in for sells
    trade_date    TEXT NOT NULL,
    settle_date   TEXT NOT NULL,
    status        TEXT NOT NULL,
    booked_at     TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trades_settle ON trades (settle_date);

-- Every state change, so a trade's path is auditable.
CREATE TABLE IF NOT EXISTS status_history (
    id           INTEGER PRIMARY KEY,
    trade_id     TEXT NOT NULL REFERENCES trades(trade_id),
    from_status  TEXT,
    to_status    TEXT NOT NULL,
    ts           TEXT NOT NULL,
    reason       TEXT
);
CREATE INDEX IF NOT EXISTS idx_history_trade ON status_history (trade_id);

-- Broker confirmations as received. Kept exactly as sent so any break can be re-checked.
CREATE TABLE IF NOT EXISTS confirms (
    confirm_id    TEXT PRIMARY KEY,
    trade_id      TEXT,                      -- the broker's reference to our order id
    symbol        TEXT,
    side          TEXT,
    qty           REAL,
    price         REAL,
    trade_date    TEXT,
    settle_date   TEXT,
    source_file   TEXT NOT NULL,
    received_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_confirms_trade ON confirms (trade_id);

-- The exceptions queue: every break a person needs to look at.
CREATE TABLE IF NOT EXISTS exceptions (
    id           INTEGER PRIMARY KEY,
    trade_id     TEXT,                       -- NULL when the confirm matches no trade of ours
    confirm_id   TEXT,
    reason       TEXT NOT NULL,              -- PRICE_MISMATCH, QTY_MISMATCH, NO_CONFIRM, ...
    detail       TEXT NOT NULL,
    opened_at    TEXT NOT NULL,
    resolved_at  TEXT,
    resolution   TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_exceptions_unique
    ON exceptions (COALESCE(trade_id, ''), COALESCE(confirm_id, ''), reason);
