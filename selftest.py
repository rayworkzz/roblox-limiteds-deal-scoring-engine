"""Offline tests with synthetic data - no network needed.   python selftest.py

Covers the parts implemented so far.
"""
import math
from datetime import date, timedelta

import numpy as np

from models import assess, deal_pct, ema, factor_from_perf, rsi, short_term_trend, simple_score, tier_for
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
        "priceDataPoints": [{"value": 50_000 - i * 100, "date": f"2026-10-{i+1:02d}T00:00:00Z"} for i in range(20)],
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

    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()


# TODO: tests for seasonal_tilt (a fake December peak should give a positive
# Nov->Dec tilt), the extra performance components, DealNet (bigger deal -> higher score;
# fit() lowers the loss), rap_due / candidates queries, and the cooldown.
