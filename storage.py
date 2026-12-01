"""SQLite persistence: price/volume history lives here so it survives restarts.

Current version: items + daily price/volume history. Planned work is listed at the bottom.
"""
import sqlite3                               # built into Python, no install needed
import time                                  # timestamps

SCHEMA = """
CREATE TABLE IF NOT EXISTS items(
    asset_id INTEGER PRIMARY KEY, name TEXT, rap REAL, rap_checked REAL,
    lowest REAL, lowest_seen REAL, sales INTEGER);
CREATE TABLE IF NOT EXISTS points(
    asset_id INTEGER, day TEXT, price REAL, volume REAL, PRIMARY KEY(asset_id, day));
"""
# items:  one row per item - latest RAP, lowest listing, when we last checked
# points: one row per item per day - the price/volume history the model uses


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)      # opens (or creates) the database file
        self.db.row_factory = sqlite3.Row    # rows behave like dicts: row["rap"]
        self.db.executescript(SCHEMA)        # create the tables if they don't exist yet

    def commit(self):
        self.db.commit()                     # write pending changes to disk

    # ---------------------------------------------------------------- items
    def upsert_listing(self, aid, name, lowest):
        """Insert a new item, or update its name/lowest price if it already exists."""
        self.db.execute(
            """INSERT INTO items(asset_id, name, lowest, lowest_seen) VALUES(?,?,?,?)
               ON CONFLICT(asset_id) DO UPDATE SET
                 name=excluded.name, lowest=excluded.lowest, lowest_seen=excluded.lowest_seen""",
            (aid, name, lowest, time.time()),  # ? placeholders stop SQL injection
        )

    def item(self, aid):
        """One item's row as a dict, or None."""
        row = self.db.execute("SELECT * FROM items WHERE asset_id=?", (aid,)).fetchone()
        return dict(row) if row else None

    def all_ids(self):
        """Every asset id we know about. (Stage-2/3 queries will replace this - see TODO.)"""
        return [r["asset_id"] for r in self.db.execute("SELECT asset_id FROM items")]

    def save_resale(self, aid, d):
        """Store RAP and the daily price/volume history from the resale-data endpoint."""
        pts = {}                             # day -> [price, volume]
        for p in d.get("priceDataPoints", []):  # [{"value": 41000, "date": "2026-10-01T..."}, ...]
            pts[p["date"][:10]] = [p["value"], 0.0]  # keep just YYYY-MM-DD
        for v in d.get("volumeDataPoints", []):  # same shape, value = sales that day
            day = v["date"][:10]
            if day in pts:                   # only where we also have a price
                pts[day][1] = v["value"]
        self.db.executemany(                 # one statement, many rows
            "INSERT OR REPLACE INTO points VALUES(?,?,?,?)",  # replace = re-fetching a day is safe
            [(aid, day, pv[0], pv[1]) for day, pv in pts.items()],
        )
        self.db.execute(
            "UPDATE items SET rap=?, rap_checked=?, sales=? WHERE asset_id=?",
            (d.get("recentAveragePrice"), time.time(), d.get("sales"), aid),
        )

    def series(self, aid):
        """(days, prices, volumes) for one item, oldest first."""
        rows = self.db.execute(
            "SELECT day, price, volume FROM points WHERE asset_id=? ORDER BY day", (aid,)
        ).fetchall()
        return [r["day"] for r in rows], [r["price"] for r in rows], [r["volume"] for r in rows]


# ======================================================================================
# TODO
#   1. Add PRAGMA journal_mode=WAL in __init__ (safer, faster concurrent reads).
#   2. snapshots table (asset_id, ts, rap, lowest, sales) + an index on (asset_id, ts);
#      insert a row at the end of save_resale. This is your raw data for a backtest later.
#   3. alerts table (asset_id, ts, price, rap, deal_pct, perf, net, tier) with
#      record_alert(...) and last_alert_ts(aid) = SELECT MAX(ts) ... (for the cooldown).
#   4. mark_checked(aid): set rap_checked = now even when resale_data failed.
#   5. rap_due(min_rap, refresh_h, low_recheck_h, limit): items never checked, OR
#      RAP >= 0.8*min_rap and checked longer ago than refresh_h, OR RAP below that and
#      checked longer ago than low_recheck_h; ORDER BY rap_checked, LIMIT n.
#   6. candidates(since, min_rap, pre_pct): items seen this sweep with RAP >= min_rap and
#      (rap - lowest) * 100 / rap >= pre_pct. Do the filtering in SQL, not Python.
# Learn: sqlitetutorial.net (SELECT, WHERE, ORDER BY, INSERT ... ON CONFLICT, indexes).
# ======================================================================================
