"""SQLite persistence: price/volume history lives here so it survives restarts.

Holds items, daily price/volume history, RAP snapshots and sent alerts.
"""
import sqlite3                               # built into Python, no install needed
import time                                  # timestamps

SCHEMA = """
CREATE TABLE IF NOT EXISTS items(
    asset_id INTEGER PRIMARY KEY, name TEXT, rap REAL, rap_checked REAL,
    lowest REAL, lowest_seen REAL, sales INTEGER, collectible_id TEXT);
CREATE TABLE IF NOT EXISTS points(
    asset_id INTEGER, day TEXT, price REAL, volume REAL, PRIMARY KEY(asset_id, day));
CREATE TABLE IF NOT EXISTS snapshots(
    asset_id INTEGER, ts REAL, rap REAL, lowest REAL, sales INTEGER);
CREATE INDEX IF NOT EXISTS snapshots_by_item ON snapshots(asset_id, ts);
CREATE TABLE IF NOT EXISTS alerts(
    asset_id INTEGER, ts REAL, price REAL, rap REAL, deal_pct REAL,
    perf REAL, net REAL, tier TEXT);
CREATE INDEX IF NOT EXISTS alerts_by_item ON alerts(asset_id, ts);
"""
# items:  one row per item - latest RAP, lowest listing, when we last checked
# points: one row per item per day - the price/volume history the model uses
# snapshots: RAP + lowest listing each time we refreshed an item (raw data for later analysis)
# alerts: every alert sent, used for the cooldown


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)      # opens (or creates) the database file
        self.db.row_factory = sqlite3.Row    # rows behave like dicts: row["rap"]
        self.db.execute("PRAGMA journal_mode=WAL")  # safer writes, and reads don't block
        self.db.executescript(SCHEMA)        # create the tables if they don't exist yet
        cols = [r["name"] for r in self.db.execute("PRAGMA table_info(items)")]
        if "collectible_id" not in cols:     # database made by the first version of the bot
            self.db.execute("ALTER TABLE items ADD COLUMN collectible_id TEXT")

    def commit(self):
        self.db.commit()                     # write pending changes to disk

    # ---------------------------------------------------------------- items
    def upsert_listing(self, aid, name, lowest, collectible_id=None):
        """Insert a new item, or update its name/lowest price if it already exists."""
        self.db.execute(
            """INSERT INTO items(asset_id, name, lowest, lowest_seen, collectible_id)
               VALUES(?,?,?,?,?)
               ON CONFLICT(asset_id) DO UPDATE SET
                 name=excluded.name, lowest=excluded.lowest, lowest_seen=excluded.lowest_seen,
                 collectible_id=COALESCE(excluded.collectible_id, collectible_id)""",
            (aid, name, lowest, time.time(), collectible_id),  # ? placeholders stop SQL injection
        )

    def item(self, aid):
        """One item's row as a dict, or None."""
        row = self.db.execute("SELECT * FROM items WHERE asset_id=?", (aid,)).fetchone()
        return dict(row) if row else None

    def set_lowest(self, aid, lowest):
        """Record a freshly checked lowest price without touching the name."""
        self.db.execute("UPDATE items SET lowest=?, lowest_seen=? WHERE asset_id=?",
                        (lowest, time.time(), aid))

    def mark_checked(self, aid):
        """Note a failed RAP lookup, so one broken item can't hog the budget every sweep."""
        self.db.execute("UPDATE items SET rap_checked=? WHERE asset_id=?", (time.time(), aid))

    def rap_due(self, min_rap, refresh_h, low_recheck_h, limit):
        """Items whose RAP needs refreshing: never checked first, then the stalest."""
        now = time.time()
        rows = self.db.execute(
            """SELECT asset_id FROM items
               WHERE rap_checked IS NULL
                  OR (COALESCE(rap, 0) >= :near AND rap_checked < :refresh)
                  OR (COALESCE(rap, 0) <  :near AND rap_checked < :low)
               ORDER BY rap_checked LIMIT :n""",  # NULLs sort first in SQLite
            {"near": 0.8 * min_rap, "refresh": now - refresh_h * 3600,
             "low": now - low_recheck_h * 3600, "n": limit}).fetchall()
        return [r["asset_id"] for r in rows]

    def candidates(self, since, min_rap, pre_pct):
        """Items seen since `since` that are at least pre_pct below RAP, biggest discount first."""
        rows = self.db.execute(
            """SELECT asset_id FROM items
               WHERE lowest_seen >= ? AND lowest > 0 AND rap >= ? AND rap > 0
                 AND (rap - lowest) * 100.0 / rap >= ?
               ORDER BY lowest / rap""", (since, min_rap, pre_pct)).fetchall()
        return [r["asset_id"] for r in rows]

    # ---------------------------------------------------------------- alerts
    def record_alert(self, aid, a, net, tier):
        self.db.execute("INSERT INTO alerts VALUES(?,?,?,?,?,?,?,?)",
                        (aid, time.time(), a["price"], a["rap"], a["deal_pct"], a["perf"], net, tier))

    def last_alert_ts(self, aid):
        """Time of the latest alert for this item, or 0 if there wasn't one."""
        return self.db.execute("SELECT MAX(ts) FROM alerts WHERE asset_id=?", (aid,)).fetchone()[0] or 0.0

    # ---------------------------------------------------------------- history
    def all_ids(self):
        """Every asset id we know about."""
        return [r["asset_id"] for r in self.db.execute("SELECT asset_id FROM items")]

    def save_resale(self, aid, d):
        """Store RAP and the daily price/volume history from the resale-data endpoint."""
        pts = {}                             # day -> [price, volume]
        for p in d.get("priceDataPoints") or []:  # [{"value": 41000, "date": "2026-10-01T..."}, ...]
            if p["value"]:                   # Roblox pads some histories with zero prices
                pts[p["date"][:10]] = [p["value"], 0.0]  # keep just YYYY-MM-DD
        for v in d.get("volumeDataPoints") or []:  # same shape, value = sales that day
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
        self.db.execute(                     # keep a dated copy
            """INSERT INTO snapshots SELECT asset_id, rap_checked, rap, lowest, sales
               FROM items WHERE asset_id=?""", (aid,))

    def series(self, aid):
        """(days, prices, volumes) for one item, oldest first."""
        rows = self.db.execute(
            "SELECT day, price, volume FROM points WHERE asset_id=? ORDER BY day", (aid,)
        ).fetchall()
        return [r["day"] for r in rows], [r["price"] for r in rows], [r["volume"] for r in rows]

