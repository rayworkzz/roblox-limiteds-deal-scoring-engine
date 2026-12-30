"""Does the 1-10 performance score predict anything?   python backtest.py

Walks through the stored daily history. On each test day it scores the item using only
the prices known by then, and compares that with the price change over the next 30 days.
It tests the score, not the alerts: old listing prices aren't in Roblox's history.
"""
import argparse
from datetime import date

import numpy as np

from config import CFG
from models import assess, label
from storage import Store


def run(store, horizon=30, step=7):
    """Returns a list of (score, future % change)."""
    out = []
    for aid in store.all_ids():
        days, prices, vols = store.series(aid)
        t = [date.fromisoformat(d) for d in days]
        for i in range(30, len(days), step):  # 30 points are needed for the long-term features
            later = next((j for j in range(i, len(t)) if (t[j] - t[i - 1]).days >= horizon), None)
            if later is None:                # the future isn't known yet
                break
            now = prices[i - 1]
            if not now or not prices[later]:
                continue
            a = assess(now, now, CFG.base_deal_pct, days[:i], prices[:i], vols[:i], today=t[i - 1])
            out.append((a["perf"], 100.0 * (prices[later] / now - 1)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--horizon", type=int, default=30, help="days to look ahead")
    args = ap.parse_args()
    res = run(Store(CFG.db_path), args.horizon)
    if len(res) < 30:
        raise SystemExit(f"Only {len(res)} test points - let the bot collect more history first.")
    p, ret = np.array(res).T
    print(f"{len(res)} test points, {args.horizon}-day horizon")
    for name in ("Terrible", "Bad", "Mediocre", "Good", "Excellent"):
        r = ret[[label(x) == name for x in p]]
        if len(r):
            print(f"{name:10s} n={len(r):5d}  average change {r.mean():+6.2f}%  went up {100 * (r > 0).mean():3.0f}%")
    if p.std() > 0 and ret.std() > 0:
        print(f"correlation of score with future change: {np.corrcoef(p, ret)[0, 1]:+.3f}")
    print("Test windows overlap, so treat small differences as noise.")


if __name__ == "__main__":
    main()
