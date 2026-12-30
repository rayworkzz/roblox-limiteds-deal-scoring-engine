"""Offline tests with synthetic data - no network needed.   python selftest.py"""
import math
import tempfile
import time
from datetime import date, timedelta

import numpy as np

import backtest
import main as bot
import notifier
import roblox_client
from models import (DealNet, assess, deal_pct, ema, factor_from_perf, rsi, seasonal_tilt,
                    short_term_trend, simple_score, synthetic_training_set, tier_for, trained_net)
from notifier import build_embed
from storage import Store


def make_history(days=200, drift=0.0, base=60_000, noise=0.01, seed=1):
    """Fake daily prices: a random walk in log price with an optional drift."""
    rng = np.random.default_rng(seed)        # seeded, so results are the same every run
    start = date(2026, 1, 1)
    ds, ps, vs, lp = [], [], [], math.log(base)
    for i in range(days):
        lp += drift + rng.normal(0, noise)   # each day: drift + random noise
        ds.append((start + timedelta(days=i)).isoformat())
        ps.append(math.exp(lp))              # back from log price to price
        vs.append(float(rng.poisson(6)))     # ~6 sales a day
    return ds, ps, vs


class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self.body, self.headers, self.text = status, body, headers or {}, ""

    def json(self):
        return self.body


def client_with(replies):
    """A real RobloxClient whose network is a function: url -> FakeResponse."""
    c = roblox_client.RobloxClient()
    c.urls = []
    def get(url, params=None, timeout=None):
        c.urls.append(url)
        return replies(url)
    c.s.get = get
    return c


def resale(rap, days=60):
    """A resale-data reply: flat price history ending today."""
    dates = [(date.today() - timedelta(days=i)).isoformat() + "T00:00:00Z" for i in range(days)]
    return {"recentAveragePrice": rap, "sales": 10,
            "priceDataPoints": [{"value": rap, "date": d} for d in dates],
            "volumeDataPoints": [{"value": 5, "date": d} for d in dates]}


def test_models():
    # a fake December peak: Nov -> Dec should look good, Dec -> Jan bad
    ds = [date(2024, 1, 1) + timedelta(days=i) for i in range(1000)]
    ps = [60_000 * (1.3 if d.month == 12 else 1.0) for d in ds]
    iso = [d.isoformat() for d in ds]
    assert seasonal_tilt(iso, ps, date(2026, 11, 15)) > 0.05
    assert seasonal_tilt(iso, ps, date(2026, 12, 15)) < -0.05
    assert seasonal_tilt(iso[:300], ps[:300]) is None     # not enough history

    d, p, v = make_history()
    a = assess(p[-1], p[-1] * 0.6, 25.0, d, p, v)
    assert set(a["comps"]) == {"short", "mom", "trend", "dd", "vol", "liq"}
    assert all(-1 <= c <= 1 for c in a["comps"].values())
    sparse = [(date(2026, 1, 1) + timedelta(days=10 * i)).isoformat() for i in range(40)]
    lf = assess(50_000, 30_000, 25.0, sparse, [50_000] * 40, [1] * 40)["lf"]
    assert abs(lf["avg_vol"] - 0.1) < 1e-9                # 3 sales in 30 days, not 1 a day

    X, y = synthetic_training_set(300)
    fresh = DealNet()
    before = fresh.loss(X, y)
    assert fresh.fit(X, y, epochs=5).loss(X, y) < before  # training helps
    net = trained_net()
    scores = [net.score(assess(p[-1], p[-1] * k, 25.0, d, p, v)) for k in (0.75, 0.6, 0.45, 0.3)]
    assert scores == sorted(scores), scores               # bigger deal -> higher score
    assert net.score(assess(p[-1] * 1.5, p[-1] * 0.6, 25.0, d, p, v)) < \
        net.score({**a, "deal_pct": 60.0})                # inflated RAP is marked down
    print("seasonality, components, DealNet ok:", [round(x) for x in scores])


def test_client(sleeps):
    c = client_with(lambda url: FakeResponse(429, headers={"Retry-After": "7"}))
    assert c._get("x") is None and sleeps.count(7.0) == 3
    try:
        c._get("x")
        raise AssertionError("five 429s in a row should raise RateLimited")
    except roblox_client.RateLimited:
        pass
    c = client_with(lambda url: FakeResponse(404))
    assert c._get("x") is None and len(c.urls) == 1       # no pointless retries
    c = client_with(lambda url: FakeResponse(503))
    assert c._get("x") is None and len(c.urls) == 3       # 5xx is retried
    assert client_with(lambda url: FakeResponse(401)).lowest_resale("abc") == (False, None)
    assert client_with(lambda url: FakeResponse(200, {"data": []})).lowest_resale("abc") == (True, None)
    c = client_with(lambda url: FakeResponse(200, {"data": [{"price": 9}, {"price": 5}]}))
    assert c.lowest_resale("abc") == (True, 5)
    c = client_with(lambda url: FakeResponse(200, {}, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "40"}))
    c._get("x")
    sleeps.clear()
    c._get("x")
    assert 39 < sleeps[0] <= 41                           # allowance used up -> waits for the reset
    print("client ok")


def test_storage():
    st = Store(":memory:")
    for aid, rap, age_h in [(1, None, None), (2, 90_000, 13), (3, 90_000, 1), (4, 1_000, 13), (5, 1_000, 49)]:
        st.upsert_listing(aid, "x", 100)
        st.db.execute("UPDATE items SET rap=?, rap_checked=? WHERE asset_id=?",
                      (rap, age_h and time.time() - age_h * 3600, aid))
    assert st.rap_due(50_000, 12, 48, 10) == [1, 5, 2]    # unchecked first, then stalest
    assert st.rap_due(50_000, 12, 48, 1) == [1]
    assert st.candidates(0, 50_000, 20) == [2, 3] and st.candidates(time.time() + 1, 50_000, 20) == []

    with tempfile.TemporaryDirectory() as tmp:            # a database from the first version
        import sqlite3
        old = sqlite3.connect(tmp + "/old.db")
        old.execute("CREATE TABLE items(asset_id INTEGER PRIMARY KEY, name TEXT, rap REAL, "
                    "rap_checked REAL, lowest REAL, lowest_seen REAL, sales INTEGER)")
        old.execute("INSERT INTO items(asset_id, name) VALUES(7, 'Old Hat')")
        old.commit()
        old.close()
        st = Store(tmp + "/old.db")
        assert st.item(7)["name"] == "Old Hat" and st.item(7)["collectible_id"] is None
        st.db.close()
    print("storage ok")


def test_sweep():
    """The whole funnel against a fake Roblox and a fake Discord."""
    listing = lambda i, price: {"id": i, "name": f"Hat {i}", "itemType": "Asset",
                                      "itemRestrictions": ["Limited"], "lowestResalePrice": price,
                                      "collectibleItemId": f"c{i}"}
    live = {"c1": 30_000, "c2": 58_000, "c4": 30_000}        # 2 was cheap, but that copy has gone
    def roblox(url):
        if url.endswith("/4/details"):                    # watchlist lookup
            return FakeResponse(200, listing(4, 30_000))
        if "catalog" in url:
            return FakeResponse(200, {"data": [
                listing(1, 30_000), listing(2, 30_000), listing(3, 59_000),
                listing(5, 30_000)]})
        if "resale-data" in url:
            return FakeResponse(200, resale(60_000))
        cid = url.split("/")[-2]
        if cid == "c5":
            return FakeResponse(401)                      # live check refused
        return FakeResponse(200, {"data": [{"price": live[cid]}]})

    posts = []
    def post(url, headers, json, timeout):
        posts.append(json["embeds"][0])
        return FakeResponse(429, {"retry_after": 1}) if len(posts) == 1 else FakeResponse(200)
    real_post, real_list = notifier.requests.post, bot.read_watchlist
    notifier.requests.post, bot.read_watchlist = post, lambda path: [4]
    try:
        st, net, c = Store(":memory:"), trained_net(), client_with(roblox)
        assert bot.sweep(c, st, net, dry_run=False) == 3
        assert {p["title"][-5:] for p in posts} == {"Hat 1", "Hat 4", "Hat 5"} and len(posts) == 4
        note = {p["title"][-5:]: any(f["name"] == "Note" for f in p["fields"]) for p in posts}
        assert note == {"Hat 1": False, "Hat 4": False, "Hat 5": True}
        assert not any("/c3/resellers" in u for u in c.urls)  # not cheap -> no extra request
        assert bot.sweep(c, st, net, dry_run=False) == 0  # cooldown
    finally:
        notifier.requests.post, bot.read_watchlist = real_post, real_list
    print("full sweep ok")


def test_backtest():
    st = Store(":memory:")
    for aid, drift in [(1, 0.004), (2, -0.004)]:
        st.upsert_listing(aid, "x", 1)
        st.db.executemany("INSERT INTO points VALUES(?,?,?,?)",
                          [(aid, *row) for row in zip(*make_history(drift=drift, seed=aid))])
    res = np.array(backtest.run(st))
    assert len(res) > 30 and np.corrcoef(res.T)[0, 1] > 0.3  # steady trends are predictable
    print("backtest ok")


def main():
    # 1. basics
    assert abs(deal_pct(50_000, 30_000) - 40.0) < 1e-9
    assert ema(np.array([1.0, 1.0, 1.0]), 3)[-1] == 1.0   # EMA of a constant is that constant
    assert rsi(list(range(20))) == 100.0                  # only ever goes up -> RSI 100
    print("basics ok")

    # 2. worked example: RAP 50k, last five sales 42k, 41k, 44k, 36k, 43k
    s = short_term_trend(50_000, [42_000, 41_000, 44_000, 36_000, 43_000])
    print("worked example:", {k: round(v, 3) for k, v in s.items()})
    assert s["bad"] > 0.2, "this price path should read as a decline"

    # 3. falling item should need a bigger discount than a rising one
    out = {}
    for name, drift in [("falling", -0.004), ("flat", 0.0), ("rising", 0.004)]:
        d, p, v = make_history(drift=drift)
        out[name] = a = assess(p[-1], p[-1] * 0.6, 25.0, d, p, v)
        print(f"{name:8s} P={a['perf']:.2f} {a['label']:9s} threshold={a['threshold']:.1f}%")
    assert out["falling"]["threshold"] > out["flat"]["threshold"] > out["rising"]["threshold"]

    # 4. factor curve
    assert factor_from_perf(1) > 1 > factor_from_perf(10)
    assert abs(factor_from_perf(5.5) - 1) < 1e-9

    # 5. storage round trip + embed
    st = Store(":memory:")                   # in-memory database, nothing written to disk
    st.upsert_listing(1365767, "Test Hat", 30_000)
    st.save_resale(1365767, {
        "recentAveragePrice": 50_000, "sales": 100,
        "priceDataPoints": [{"value": 50_000 - i * 100, "date": f"2026-10-{i+1:02d}T00:00:00Z"} for i in range(20)] + [{"value": 0, "date": "2024-07-21T23:30:21.82Z"}],
        "volumeDataPoints": [{"value": 3, "date": f"2026-10-{i+1:02d}T00:00:00Z"} for i in range(20)]})
    days, prices, vols = st.series(1365767)
    assert len(prices) == 20 and vols[0] == 3
    item = st.item(1365767)
    a = assess(item["rap"], item["lowest"], 25.0, days, prices, vols)
    score = simple_score(a)
    tier, colour = tier_for(score)
    emb = build_embed(item, a, tier, colour, score)
    assert emb["color"] == colour and emb["url"].endswith("/1365767")
    print("embed ok:", emb["title"])

    test_models()
    test_storage()
    sleeps, real_sleep = [], time.sleep
    time.sleep = sleeps.append               # don't really wait during tests
    try:
        test_client(sleeps)
        test_sweep()
    finally:
        time.sleep = real_sleep
    test_backtest()

    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
