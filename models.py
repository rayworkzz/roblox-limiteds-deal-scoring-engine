"""All the maths. Pure NumPy, no network, so it can be unit-tested.

Pipeline for one item:
  1. short_term_trend()  last 5 sales, log-linear regression          (done)
  2. long_features()     EMA/MACD, RSI, 90d trend, volatility, drawdown, liquidity   (done)
  3. seasonal_tilt()     month-of-year effect (needs ~18 months of data)          (TODO)
  4. performance()       blend into a 1-10 score P                     (3 of 7 parts so far)
  5. factor + threshold                                                (done)
  6. DealNet             neural net grades the deal 0-100   (TODO - simple rule for now)
"""
import math                                  # tanh, sqrt for single numbers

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
def long_features(prices, volumes):
    """Stock-style indicators from the daily history. Returns None if fewer than 30 points."""
    p = np.asarray(prices, dtype=float)      # daily average prices as a float array
    p = p[p > 0]                             # drop bad (zero) points so logs/ratios are safe
    if len(p) < 30:                          # too little history for EMA30 / RSI etc.
        return None                          # the scoring step will just leave these out
    if len(volumes):                         # if we have volume data...
        v = np.asarray(volumes[-len(p):], dtype=float)  # ...line it up with the last len(p) prices
    else:                                    # no volume data at all
        v = np.zeros(len(p))                 # treat as zero sales/day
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
        "avg_vol": float(v[-30:].mean()),                    # average sales per day: liquidity
        "n": int(len(p)),                                    # number of points used
    }


# ====================================================================== 3. seasonality (TODO)
# seasonal_tilt(days, prices, today)   (return None if fewer than ~540 days)
#   # detrend: fit log(price) = a + b * t, resid = log(price) - (a + b * t)
#   # for each calendar month m: idx[m] = mean(resid in month m) * k / (k + 2)
#   #   where k = number of distinct years seen (shrinks months with little data)
#   # tilt = idx[next month] - idx[this month]
def seasonal_tilt(days, prices, today=None):
    """Not implemented yet: always 'not enough data'."""
    return None                              # None = performance() leaves seasonality out


# ====================================================================== 4. performance score
# Currently uses 3 of the 7 components (short, mom, trend).
# TODO: add these components inside performance(), each in [-1, 1], + = good:
#   # dd     = 1 - 2 * tanh(drawdown / 0.3)
#   # vol    = clip((0.03 - vol) / 0.03, -1, 1)
#   # liq    = clip(2 * (log1p(avg_vol) / log1p(20) - 0.5), -1, 1)
#   # season = tanh(tilt / 0.08)          (only when seasonal_tilt() isn't None)
WEIGHTS = {"short": 0.25, "mom": 0.20, "trend": 0.15, "dd": 0.10,
           "season": 0.10, "vol": 0.10, "liq": 0.10}  # how much each component counts


def performance(short, lf, season):
    """Blend the components (each in [-1, 1], + = good) into a 1-10 score."""
    comps = {"short": -short["bad"]}         # falling price ('bad' > 0) counts against the item
    if lf:                                   # long-term features exist (>= 30 days of history)
        comps["mom"] = 0.7 * math.tanh(lf["macd"] * 10) + 0.3 * (lf["rsi"] - 50) / 50  # momentum
        comps["trend"] = math.tanh(lf["slope90"] * 30 / 0.05)  # 5% rise per 30 days -> 0.76
        # TODO: comps["dd"], comps["vol"], comps["liq"] and (if season is not None) comps["season"]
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
    lf = long_features(prices, volumes)      # section 2 (None if < 30 days)
    season = seasonal_tilt(days, prices, today)  # section 3 (None for now)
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
# A simple rule grades deals for now. TODO: replace it with DealNet.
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
    """Interim grade 0-100: how far the deal beats its threshold, plus item quality."""
    margin = clip((a["deal_pct"] - a["threshold"]) / 30.0, 0.0, 1.0)  # 30 points over -> maxed
    quality = (a["perf"] - 1) / 9            # 1-10 score rescaled to 0-1
    return 100.0 * (0.7 * margin + 0.3 * quality)  # 70% margin, 30% quality


# TODO: DealNet - replaces simple_score()
# Inputs (6):
#   # margin  = clip((deal% - threshold) / 30, 0, 1.5)
#   # depth   = clip(deal% / 60, 0, 1.5)
#   # quality = (P - 5.5) / 4.5
#   # liq     = clip(log1p(avg_vol) / log1p(20), 0, 1)
#   # risk    = clip(vol / 0.06, 0, 1)
#   # infl    = clip((rap / med30 - 1) / 0.5, 0, 1)        flags an inflated RAP
# Network: 6 inputs -> 4 tanh hidden units -> 1 sigmoid output
#   # h = tanh(W1 @ x + b1);  y = sigmoid(W2 @ h + b2);  score = 100 * y
# Training (fit): plain SGD on log-loss
#   # dz2 = y - target
#   # dz1 = (dz2 * W2) * (1 - h^2)
#   # W2 -= lr * dz2 * h;      b2 -= lr * dz2
#   # W1 -= lr * outer(dz1, x); b1 -= lr * dz1
# Then in main.py swap simple_score(a) for net.score(a).


# ======================================================================================
# HOW THE FINISHED PARTS WORK (basics, section 1, section 2)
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
# ======================================================================================
