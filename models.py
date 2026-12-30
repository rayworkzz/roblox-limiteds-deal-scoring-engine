"""All the maths. Pure NumPy, no network, so it can be unit-tested.

Pipeline for one item:
  1. short_term_trend()  last 5 sales, log-linear regression          (done)
  2. long_features()     EMA/MACD, RSI, 90d trend, volatility, drawdown, liquidity   (done)
  3. seasonal_tilt()     month-of-year effect (needs ~18 months of data)          (done)
  4. performance()       blend into a 1-10 score P                     (done)
  5. factor + threshold                                                (done)
  6. DealNet             neural net grades the deal 0-100              (done)
"""
import math                                  # tanh, sqrt for single numbers
from datetime import date                    # calendar maths for seasonality and liquidity

import numpy as np                           # arrays, logs, least-squares fitting


# ====================================================================== basics
def deal_pct(rap, price):
    """How far below RAP the listing is, as a percentage."""
    return 100.0 * (rap - price) / rap       # e.g. RAP 50k, price 30k -> 40.0


def ema(x, span):
    """Exponential moving average: recent values count more than old ones."""
    a = 2.0 / (span + 1.0)                   # smoothing factor: span 7 -> 0.25, span 30 -> ~0.065
    out = np.empty(len(x))                   # output array, same length as the input
    out[0] = x[0]                            # start the average at the first value
    for i in range(1, len(x)):               # walk forward through the series
        out[i] = a * x[i] + (1 - a) * out[i - 1]  # blend today's value with yesterday's average
    return out                               # whole EMA series; callers usually take out[-1]


def rsi(prices, n=14):
    """Relative Strength Index over the last n moves (0-100, 50 = neutral)."""
    d = np.diff(prices)                      # day-to-day changes: d[i] = p[i+1] - p[i]
    if len(d) < n:                           # not enough history for a meaningful RSI...
        return 50.0                          # ...so return neutral
    up = np.clip(d[-n:], 0, None).mean()     # average gain (losses set to 0)
    dn = np.clip(-d[-n:], 0, None).mean()    # average loss as a positive number (gains set to 0)
    if dn == 0:                              # no down days at all...
        return 100.0                         # ...is maximum strength (and avoids dividing by 0)
    return 100.0 - 100.0 / (1.0 + up / dn)   # standard RSI formula; up/dn is the "relative strength"


def clip(x, lo, hi):
    """Keep a single number inside [lo, hi]."""
    return max(lo, min(hi, x))               # min caps the top, max lifts the bottom


# ====================================================================== 1. short-term trend
def short_term_trend(rap_ref, sales):
    """How hard has the price been falling over the last (up to) 5 sales?

    Returns 'bad' in [-1, 1]: positive = falling (bad), negative = rising (good).
    """
    p = np.asarray(sales[-5:], dtype=float)  # take the last 5 sale prices as floats
    p = p[p > 0]                             # drop zero/negative prices: log() needs positive numbers
    if len(p) < 3 or rap_ref <= 0:           # a line through fewer than 3 points means nothing
        return {"bad": 0.0, "slope_pct": 0.0, "drop_pct": 0.0, "r2": 0.0}  # neutral answer
    x = np.arange(len(p))                    # x = 0, 1, 2, ... (sale index)
    y = np.log(p)                            # y = log price, so the slope is a % change per sale
    slope, icpt = np.polyfit(x, y, 1)        # least-squares straight line y = icpt + slope * x
    fitted = slope * x + icpt                # the line's predicted log prices
    ss_res = float(((y - fitted) ** 2).sum())    # error left over after fitting the line
    ss_tot = float(((y - y.mean()) ** 2).sum())  # total spread of the data around its mean
    r2 = 0.0 if ss_tot == 0 else max(0.0, 1 - ss_res / ss_tot)  # R^2: share of spread the line explains
    slope_pct = 100.0 * float(slope)         # log slope 0.02 is roughly +2% per sale
    drop_pct = 100.0 * (1 - p.mean() / rap_ref)  # how far the recent average sits below the old RAP
    slope_term = math.tanh(-slope_pct / 2)   # falling 2%/sale -> 0.76; tanh squashes into (-1, 1)
    drop_term = math.tanh(drop_pct / 15)     # 15% below old RAP -> 0.76
    bad = 0.6 * slope_term * math.sqrt(r2) + 0.4 * drop_term  # trust the slope only as much as the fit
    return {"bad": bad, "slope_pct": slope_pct, "drop_pct": float(drop_pct), "r2": r2}


# ====================================================================== 2. long-term features
def long_features(prices, volumes, days=None):
    """Stock-style indicators from the daily history. Returns None if fewer than 30 points."""
    p = np.asarray(prices, dtype=float)      # daily average prices as a float array
    p = p[p > 0]                             # drop bad (zero) points so logs/ratios are safe
    if len(p) < 30:                          # too little history for EMA30 / RSI etc.
        return None                          # the scoring step will just leave these out
    if len(volumes):                         # if we have volume data...
        v = np.asarray(volumes[-len(p):], dtype=float)  # ...line it up with the last len(p) prices
    else:                                    # no volume data at all
        v = np.zeros(len(p))                 # treat as zero sales/day
    avg_vol = float(v[-30:].mean())          # average sales per stored day
    if days and len(volumes):                # with dates we can count days that had no sales too
        end = date.fromisoformat(days[-1]).toordinal()  # newest day in the history
        avg_vol = sum(q for d, q in zip(days, volumes)
                      if end - date.fromisoformat(d).toordinal() < 30) / 30.0
    lp = np.log(p)                           # log prices: differences become % returns
    w = lp[-90:]                             # last 90 days of log price (or fewer if less exists)
    slope90 = float(np.polyfit(np.arange(len(w)), w, 1)[0])  # trend: log-price change per day
    rets = np.diff(lp[-61:])                 # last 60 daily log returns (61 prices -> 60 changes)
    return {
        "macd": float(ema(p, 7)[-1] / ema(p, 30)[-1] - 1),  # fast EMA vs slow EMA: >0 = upward momentum
        "rsi": float(rsi(p, 14)),                            # 14-day RSI
        "slope90": slope90,                                  # 90-day trend (per day)
        "vol": float(rets.std()) if len(rets) > 1 else 0.0,  # volatility = std of daily log returns
        "drawdown": float(1 - p[-1] / p[-180:].max()),       # how far below the 6-month peak we are
        "med30": float(np.median(p[-30:])),                  # robust "normal price" for the last month
        "avg_vol": float(avg_vol),                           # average sales per day: liquidity
        "n": int(len(p)),                                    # number of points used
    }


# ====================================================================== 3. seasonality
def seasonal_tilt(days, prices, today=None):
    """Expected log-price change from this calendar month to the next.

    Returns None with less than ~18 months of history (newer items won't have that much).
    """
    pts = [(date.fromisoformat(d), p) for d, p in zip(days, prices) if p and p > 0]
    if len(pts) < 60 or (pts[-1][0] - pts[0][0]).days < 540:  # too few points or too short a span
        return None
    t = np.array([d.toordinal() for d, _ in pts], dtype=float)  # real dates, so gaps are handled
    t -= t[0]                                # start at 0 to keep the fit numerically stable
    y = np.log([p for _, p in pts])          # log prices
    b, a = np.polyfit(t, y, 1)               # overall trend: y = a + b * t
    resid = y - (a + b * t)                  # what's left once the trend is removed
    idx = {}                                 # month -> how far above/below trend it usually is
    for m in range(1, 13):
        mask = np.array([d.month == m for d, _ in pts])
        if mask.sum() >= 10:                 # a handful of sales says nothing about a month
            k = len({d.year for d, _ in pts if d.month == m})  # distinct years seen
            idx[m] = float(resid[mask].mean()) * k / (k + 2)   # shrink months with few years
    now = (today or date.today()).month
    nxt = now % 12 + 1                       # December wraps round to January
    if now not in idx or nxt not in idx:     # one of the two months has too little data
        return None
    return idx[nxt] - idx[now]               # positive = next month is usually higher


# ====================================================================== 4. performance score
# Seven components, each in [-1, 1], + = good. Missing ones are left out and the rest re-weighted.
WEIGHTS = {"short": 0.25, "mom": 0.20, "trend": 0.15, "dd": 0.10,
           "season": 0.10, "vol": 0.10, "liq": 0.10}  # how much each component counts


def performance(short, lf, season):
    """Blend the components (each in [-1, 1], + = good) into a 1-10 score."""
    comps = {"short": -short["bad"]}         # falling price ('bad' > 0) counts against the item
    if lf:                                   # long-term features exist (>= 30 days of history)
        comps["mom"] = 0.7 * math.tanh(lf["macd"] * 10) + 0.3 * (lf["rsi"] - 50) / 50  # momentum
        comps["trend"] = math.tanh(lf["slope90"] * 30 / 0.05)  # 5% rise per 30 days -> 0.76
        comps["dd"] = 1 - 2 * math.tanh(lf["drawdown"] / 0.3)  # at the peak -> 1, 30% below -> -0.52
        comps["vol"] = clip((0.03 - lf["vol"]) / 0.03, -1, 1)  # calm -> 1, 6%+ a day -> -1
        comps["liq"] = clip(2 * (math.log1p(lf["avg_vol"]) / math.log1p(20) - 0.5), -1, 1)  # 20/day -> 1
    if season is not None:                   # only with ~18 months of stored history
        comps["season"] = math.tanh(season / 0.08)  # next month usually 8% higher -> 0.76
    wsum = sum(WEIGHTS[k] for k in comps)    # total weight of the components we actually have
    s = sum(WEIGHTS[k] * c for k, c in comps.items()) / wsum  # weighted average, in [-1, 1]
    p = 5.5 + 4.5 * clip(1.5 * s, -1, 1)     # map [-1, 1] onto [1, 10]; 1.5x stretches mid values
    return clip(p, 1.0, 10.0), comps         # the score and the parts (for the Discord embed)


def label(p):
    """Turn a 1-10 score into a word."""
    if p < 3:                                # 1 - 3
        return "Terrible"
    if p < 5:                                # 3 - 5
        return "Bad"
    if p < 6.5:                              # 5 - 6.5
        return "Mediocre"
    if p < 8.5:                              # 6.5 - 8.5
        return "Good"
    return "Excellent"                       # 8.5 - 10


# ====================================================================== 5. factor + threshold
def factor_from_perf(p):
    """~1.35 at P=1 (need a bigger discount), 1.0 at P=5.5, ~0.74 at P=10 (smaller discount)."""
    return math.exp(-0.3 * (p - 5.5) / 4.5)  # exponential, so it's always positive and smooth


def assess(rap, price, base_pct, days, prices, volumes, today=None):
    """Everything the notifier needs to know about one item at one price."""
    ref = prices[-6] if len(prices) >= 6 else rap  # the price just before the last 5 sales
    short = short_term_trend(ref, prices)    # section 1
    lf = long_features(prices, volumes, days)    # section 2 (None if < 30 days)
    season = seasonal_tilt(days, prices, today)  # section 3 (None if < ~18 months)
    p, comps = performance(short, lf, season)    # section 4
    f = factor_from_perf(p)                  # section 5
    return {
        "rap": rap, "price": price,          # inputs, kept for the embed
        "deal_pct": deal_pct(rap, price),    # how big the discount actually is
        "base_pct": base_pct, "factor": f,   # the threshold maths, shown in the embed
        "threshold": base_pct * f,           # discount this item needs to count as a deal
        "perf": p, "label": label(p),        # 1-10 score and its word
        "short": short, "lf": lf, "season": season, "comps": comps,  # details for the embed
    }


# ====================================================================== 6. deal grade
# DealNet (below) grades deals; simple_score() is kept as a readable baseline.
TIERS = [                                    # (min score, name, Discord colour as hex)
    (85, "Yellow", 0xF1C40F),
    (72, "Purple", 0x9B59B6),
    (58, "Blue", 0x3498DB),
    (45, "Green", 0x2ECC71),
    (0, "Grey", 0x95A5A6),
]


def tier_for(score):
    """Map a 0-100 score to (tier name, colour)."""
    for lo, name, colour in TIERS:           # TIERS is ordered best-first
        if score >= lo:                      # first tier whose floor we clear
            return name, colour
    return TIERS[-1][1], TIERS[-1][2]        # safety net for negative scores


def simple_score(a):
    """Baseline grade 0-100: how far the deal beats its threshold, plus item quality."""
    margin = clip((a["deal_pct"] - a["threshold"]) / 30.0, 0.0, 1.0)  # 30 points over -> maxed
    quality = (a["perf"] - 1) / 9            # 1-10 score rescaled to 0-1
    return 100.0 * (0.7 * margin + 0.3 * quality)  # 70% margin, 30% quality


def net_inputs(a):
    """The six numbers DealNet looks at, from an assess() result."""
    lf = a["lf"]
    if lf:
        liq = clip(math.log1p(lf["avg_vol"]) / math.log1p(20), 0, 1)  # can you resell it?
        risk = clip(lf["vol"] / 0.06, 0, 1)                           # how jumpy is the price?
        infl = clip((a["rap"] / lf["med30"] - 1) / 0.5, 0, 1)         # RAP pushed above normal?
    else:                                    # under 30 days of history: assume illiquid, some risk
        liq, risk, infl = 0.0, 0.5, 0.0
    return np.array([
        clip((a["deal_pct"] - a["threshold"]) / 30, 0, 1.5),  # margin over the threshold
        clip(a["deal_pct"] / 60, 0, 1.5),                     # raw depth of the discount
        (a["perf"] - 5.5) / 4.5,                              # item quality, -1 to 1
        liq, risk, infl,
    ])


class DealNet:
    """6 inputs -> 4 tanh hidden units -> 1 sigmoid output, times 100."""

    def __init__(self, seed=0):
        rng = np.random.default_rng(seed)    # seeded: same start every run
        self.W1 = rng.normal(0, 0.5, (4, 6))
        self.b1 = np.zeros(4)
        self.W2 = rng.normal(0, 0.5, 4)
        self.b2 = 0.0

    def _forward(self, x):
        h = np.tanh(self.W1 @ x + self.b1)   # hidden layer
        z = clip(float(self.W2 @ h + self.b2), -30, 30)  # clip so exp() can't overflow
        return h, 1.0 / (1.0 + math.exp(-z))  # sigmoid output in (0, 1)

    def score(self, a):
        """Grade an assess() result 0-100."""
        return 100.0 * self._forward(net_inputs(a))[1]

    def loss(self, X, y):
        """Mean log-loss over a data set."""
        out = np.clip([self._forward(x)[1] for x in X], 1e-9, 1 - 1e-9)
        return float(-(y * np.log(out) + (1 - y) * np.log(1 - out)).mean())

    def fit(self, X, y, epochs=30, lr=0.05, seed=0):
        """Plain stochastic gradient descent on log-loss."""
        rng = np.random.default_rng(seed)
        for _ in range(epochs):
            for i in rng.permutation(len(X)):  # new random order each epoch
                x = X[i]
                h, out = self._forward(x)
                dz2 = out - y[i]                          # output error
                dz1 = (dz2 * self.W2) * (1 - h ** 2)      # pushed back through tanh
                self.W2 -= lr * dz2 * h
                self.b2 -= lr * dz2
                self.W1 -= lr * np.outer(dz1, x)
                self.b1 -= lr * dz1
        return self


def synthetic_training_set(n=2000, seed=0):
    """Made-up deals graded by a hand-written rule (NOT real trade outcomes)."""
    rng = np.random.default_rng(seed)
    X = np.column_stack([rng.uniform(0, 1.5, n), rng.uniform(0.2, 1.5, n), rng.uniform(-1, 1, n),
                         rng.uniform(0, 1, n), rng.uniform(0, 1, n),
                         rng.uniform(0, 1, n) * (rng.random(n) < 0.5)])  # half have a normal RAP
    # good: margin, depth, quality, liquidity.  bad: risk, inflated RAP
    y = 0.22 + X @ np.array([0.45, 0.15, 0.15, 0.10, -0.15, -0.30])
    return X, np.clip(y, 0.02, 0.98)


def trained_net():
    """A DealNet trained on the synthetic set. Takes about a second, once at startup."""
    return DealNet().fit(*synthetic_training_set())


# ======================================================================================
# HOW THIS FILE WORKS
# --------------------------------------------------------------------------------------
# BASICS
#   deal_pct: the discount vs RAP. RAP 50,000 and price 30,000 -> 40% off.
#
#   ema: an exponential moving average. Each new point gets weight alpha = 2/(span+1)
#     and the old average keeps the rest, so old prices fade out gradually instead of
#     dropping off a cliff like a simple moving average. EMA7 reacts fast, EMA30 slowly.
#
#   rsi: compares the average size of up-moves to down-moves over the last 14 days.
#     RSI = 100 - 100/(1 + up/down). All up days -> 100, all down -> 0, balanced -> 50.
#     Above ~70 is "overbought", below ~30 "oversold".
#
# SECTION 1 - SHORT-TERM TREND (last 5 sales)
#   We fit a straight line to log(price) against sale number. Working in logs means the
#   slope is a percentage change per sale, so a 50k item and a 500k item are comparable.
#     - slope_pct: % change per sale (negative = falling)
#     - R^2: how well a straight line fits (1 = perfect line, 0 = pure noise). A steep
#       slope through noisy points shouldn't be trusted, so the slope term is
#       multiplied by sqrt(R^2).
#     - drop_pct: how far the recent average is below the RAP from before these sales.
#   tanh squashes each term into (-1, 1) so one extreme value can't dominate. The two
#   terms are mixed 60/40 into 'bad': +1 = clearly crashing, -1 = clearly rising.
#
#   Worked example: RAP 50k, sales 42k, 41k, 44k, 36k, 43k. The prices are ~17% below
#   RAP (drop term ~0.82) and the line through them slopes down slightly but fits
#   poorly, so 'bad' comes out clearly positive, mostly from the drop.
#
# SECTION 2 - LONG-TERM FEATURES (daily history, needs >= 30 days)
#   macd     EMA7/EMA30 - 1. Positive when recent prices run above the longer average,
#            i.e. momentum is up.
#   rsi      as above, on daily prices.
#   slope90  straight-line slope of log price over the last 90 days: the main trend.
#            0.001 per day is about +3% per month.
#   vol      standard deviation of daily log returns over 60 days. 0.01 = prices
#            typically move ~1% a day. Higher = riskier.
#   drawdown 1 - today / highest price in 6 months. 0.2 = 20% below the recent peak.
#   med30    median price over 30 days. The median ignores one-off spikes, so later we
#            compare RAP to it to spot RAP that's been pushed up artificially.
#   avg_vol  average sales per day over 30 days: liquidity (can you actually resell it?).
#
#   Returning None when there's too little data lets the scoring step simply drop
#   these components instead of guessing.
#
# SECTION 3 - SEASONALITY
#   Remove the straight-line trend, then see which calendar months usually sit above or
#   below it. k/(k+2) shrinks months seen in only a year or two, as they may be flukes.
#
# SECTION 6 - DEALNET
#   There are no real "was this a good deal?" labels yet, so the network is trained to
#   copy a hand-written rule over made-up deals. It is therefore a smooth version of that
#   rule, not something learned from the market. Once the alerts and snapshots tables hold
#   real outcomes, build X and y from them and call fit() with those instead.
# ======================================================================================
