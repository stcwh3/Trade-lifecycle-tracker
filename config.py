"""Settings for the trade lifecycle tracker."""
import os

# tradeops is the source of executed trades. Opened read-only: this project never writes to it.
TRADEOPS_DB = os.environ.get("TRADEOPS_DB", "../tradeops/tradeops.db")

DB_PATH = os.environ.get("TLT_DB", "lifecycle.db")
HOLIDAYS_FILE = os.environ.get("TLT_HOLIDAYS", "us_settlement_holidays.csv")

# US equities settle one business day after the trade date (T+1) since May 28, 2024.
SETTLEMENT_LAG_DAYS = 1
