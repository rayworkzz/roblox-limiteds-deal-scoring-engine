# Quantitative Deal-Scoring Engine for Roblox Limiteds

> **Status: feature complete.** Every planned feature is built and covered by offline tests (`python selftest.py`). The deal grader is trained on synthetic examples, not real trade outcomes.

## Quick start

```bash
pip install -r requirements.txt
python selftest.py                  # offline tests
python main.py --once --dry-run     # one real sweep, prints alerts instead of posting
```

To post to Discord, copy `.env.example` to `.env`, fill it in, and run `python main.py`. A sweep makes one request every 2-3.5 seconds, and pauses when Roblox's rate limit is reached, so it takes several minutes. RAP lookups are capped at 150 per sweep, so covering every limited for the first time takes several sweeps.

## What this project is

A Python engine that spots underpriced Roblox limited items on the resale market and posts alerts to Discord.

It extends a simpler deal-alert bot I wrote in 2024. That bot flagged any item listed a fixed percentage below its RAP (recent average price). This version treats each item like a stock. It looks at the item's price history and decides how big a discount is needed before a listing counts as a real deal:

- An item in a **healthy uptrend** needs a *smaller* discount to be worth alerting on.
- An item that is **crashing, volatile or illiquid** needs a *bigger* discount.

Qualifying deals are then graded by a small neural network into five colour-coded Discord alert tiers.

> **Alert-only.** Public read-only endpoints, never log in, and never buy anything.

## Features

- **Rate-limited data pipeline**: a three-stage request funnel to keep API calls to a minimum, with at least 2 seconds between requests and backoff on HTTP 429.
- **SQLite history store**: daily price/volume points, RAP snapshots and sent alerts, so history survives restarts.
- **Stock-market-style model**: log-linear regression on recent sales, EMA/MACD momentum, RSI, volatility, drawdown, liquidity and seasonality.
- **1-10 performance score** that dynamically scales the required discount.
- **Deal-grading neural network** (NumPy): scores each deal 0-100 and maps it to Yellow / Purple / Blue / Green / Grey.
- **Discord embeds** with price, RAP, discount, rating and trend stats.
- **Offline test suite** on synthetic data, plus CI.
- **systemd deployment** on a Linux VPS.

## Pipeline

```
catalog scan (cheap, many items per request)  ->  lowest listing price per item
        |
RAP refresh (limited budget per sweep)        ->  RAP + daily price/volume history -> SQLite
        |
candidates only (looks like a deal)           ->  fresh RAP -> model -> live price re-check
        |
neural net score 0-100                        ->  tier colour -> Discord alert
```

## Model (summary)

| Step | Idea |
|------|------|
| Short-term trend | Log-linear regression over the last 5 sale prices: is the price sliding? |
| Long-term features | EMA/MACD momentum, RSI, 90-day trend, volatility, drawdown, liquidity |
| Seasonality | Month-of-year effect, only once there is enough history |
| Performance score `P` | Weighted blend of the above, mapped to 1-10 |
| Factor | `exp(-0.3 * (P - 5.5) / 4.5)`: above 1 for weak items, below 1 for strong ones |
| Threshold | `base_deal_pct x factor` |
| Deal grade | Small neural net -> 0-100 -> colour tier |

The full calculations are explained in comments in `models.py`.

## Project structure

```
main.py            scan loop + command-line options
config.py          tunable settings; secrets come from .env
roblox_client.py   throttled HTTP client with backoff
storage.py         SQLite persistence
models.py          trend, indicators, performance score, neural net
notifier.py        Discord embed builder + sender
backtest.py        checks whether the performance score predicts later prices
selftest.py        offline tests on synthetic data
deploy/            systemd service file
```

## Running it on a Linux VPS

```bash
sudo useradd --system dealbot
sudo git clone https://github.com/rayworkzz/roblox-limiteds-deal-scoring-engine /opt/roblox-deal-bot
cd /opt/roblox-deal-bot
sudo python3 -m venv venv
sudo venv/bin/pip install -r requirements.txt
sudo cp .env.example .env
sudo nano .env
sudo chown -R dealbot /opt/roblox-deal-bot
sudo chmod 600 .env
sudo cp deploy/roblox-deal-bot.service /etc/systemd/system/
sudo systemctl enable --now roblox-deal-bot
```

Logs: `journalctl -u roblox-deal-bot -f`

## Known limits

- The Roblox endpoints are unofficial and can change. If the live price check is refused, the alert is still sent, with a note saying so.
- By default it scans only limiteds made by Roblox and listed at 15,000 R$ or more. Change `catalog_creator_id` and `catalog_min_price` in `config.py` to widen that.
- Seasonality is left out for items with under about 18 months of history.
- `DealNet` copies a hand-written rule. Retraining it on real outcomes from the `alerts` and `snapshots` tables is the next step.

## Tech

Python, NumPy, SQLite, requests, Discord REST API, systemd.

## Licence

MIT, see `LICENSE`.
