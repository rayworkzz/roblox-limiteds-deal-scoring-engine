"""Entry point.   python main.py --once --dry-run   (one sweep, print alerts instead of posting)

Each sweep is a three-stage funnel, so few requests are needed:
  1. catalog scan   lowest listing price for every limited (many items per request)
  2. RAP refresh    RAP + history for the items that are due, up to a fixed budget
  3. candidates     only items that look cheap: fresh RAP -> model -> live price -> alert
"""
import argparse                              # command-line flags
import logging
import logging.handlers                      # log file that doesn't grow forever
import random
import signal                                # clean stop on Ctrl+C / systemctl stop
import sys
import time

from config import CFG
from models import assess, tier_for, trained_net
from notifier import build_embed, send_embed
from roblox_client import RateLimited, RobloxClient
from storage import Store

log = logging.getLogger("bot")

PRE_FILTER = 0.7  # the factor never drops below ~0.74, so nothing under 0.7 x base can qualify


def read_watchlist(path):
    """Asset ids from the watchlist file; anything that isn't a number is ignored."""
    try:
        with open(path, encoding="utf-8") as f:
            return [int(line) for line in map(str.strip, f) if line.isdecimal()]
    except FileNotFoundError:                # the file is optional
        return []


def refresh_rap(client, store, aid):
    """Fetch RAP + history for one item. Returns False if Roblox had nothing usable."""
    data = client.resale_data(store.item(aid)["collectible_id"])
    if data:
        store.save_resale(aid, data)
    else:
        store.mark_checked(aid)              # don't retry it until it's next due
    store.commit()
    return bool(data)


def judge(store, aid):
    """Run the model on the stored numbers. Returns (item, assessment)."""
    item = store.item(aid)
    return item, assess(item["rap"], item["lowest"], CFG.base_deal_pct, *store.series(aid))


def evaluate(client, store, net, aid, dry_run):
    """Check one candidate properly and alert if it's a deal. Returns True if alerted."""
    if time.time() - store.last_alert_ts(aid) < CFG.alert_cooldown_h * 3600:
        return False                         # already alerted recently
    if time.time() - (store.item(aid)["rap_checked"] or 0) > CFG.candidate_rap_max_age_h * 3600:
        if not refresh_rap(client, store, aid):
            return False                     # can't trust an old RAP
    item, a = judge(store, aid)
    if item["rap"] < CFG.min_rap or a["deal_pct"] < a["threshold"]:
        return False

    checked, price = client.lowest_resale(item["collectible_id"])  # is it still there?
    if checked:
        store.set_lowest(aid, price)
        store.commit()
        if not price:                        # sold, and nobody else is selling
            return False
        item, a = judge(store, aid)          # judge again at the live price
        if a["deal_pct"] < a["threshold"]:
            return False

    score = net.score(a)
    tier, colour = tier_for(score)
    if not send_embed(build_embed(item, a, tier, colour, score, checked), dry_run):
        return False
    log.info("ALERT %s %s %.1f%% (needed %.1f%%)", aid, tier, a["deal_pct"], a["threshold"])
    if not dry_run:                          # a test run mustn't silence the real alert
        store.record_alert(aid, a, score, tier)
        store.commit()
    return True


def sweep(client, store, net, dry_run):
    """One pass through the three stages. Returns the number of alerts."""
    start = time.time()

    seen = set()                             # stage 1
    for it in client.iter_limited_catalog(CFG.catalog_page_size, CFG.max_catalog_pages):
        store.upsert_listing(it["id"], it["name"], it["lowest"], it["collectible_id"])
        seen.add(it["id"])
    found = len(seen)
    for aid in read_watchlist(CFG.watchlist_file):
        if aid not in seen:                  # the catalog didn't show it, so ask directly
            it = client.item_details(aid)
            if it:
                store.upsert_listing(aid, it["name"], it["lowest"], it["collectible_id"])
    store.commit()
    log.info("catalog scan saw %d limiteds", found)
    if not found:
        log.warning("catalog scan was empty: Roblox may be down or may have changed the endpoint")

    due = store.rap_due(CFG.min_rap, CFG.rap_refresh_h, CFG.low_rap_recheck_h,
                        CFG.max_rap_lookups_per_sweep)  # stage 2
    ok = sum(refresh_rap(client, store, aid) for aid in due)
    log.info("refreshed RAP for %d of %d items due", ok, len(due))

    cands = store.candidates(start, CFG.min_rap, CFG.base_deal_pct * PRE_FILTER)  # stage 3
    sent = sum(evaluate(client, store, net, aid, dry_run) for aid in cands)
    log.info("%d candidates, %d alerts", len(cands), sent)
    return sent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="run a single sweep then exit")
    ap.add_argument("--dry-run", action="store_true", help="print embeds instead of posting")
    args = ap.parse_args()                   # args.once / args.dry_run are True or False

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(),   # screen, plus a file capped at 4 x 1 MB
                  logging.handlers.RotatingFileHandler("bot.log", maxBytes=1_000_000, backupCount=3)])
    if not args.dry_run and not (CFG.discord_token and CFG.discord_channel_id):
        raise SystemExit("Set DISCORD_BOT_TOKEN and DISCORD_CHANNEL_ID in .env (or use --dry-run)")

    for sig in (signal.SIGINT, signal.SIGTERM):  # sys.exit also interrupts a long sleep
        signal.signal(sig, lambda *_: sys.exit(0))

    store, client, net = Store(CFG.db_path), RobloxClient(), trained_net()
    while True:
        failed, pause = False, CFG.scan_interval_min * 60 + random.uniform(-60, 60)
        try:
            sweep(client, store, net, args.dry_run)
        except RateLimited:
            log.warning("Roblox is rate limiting us - ending this sweep early")
            failed, pause = True, CFG.rate_limit_rest_min * 60
        except Exception:                    # never let one bad sweep kill the bot
            log.exception("sweep failed")
            failed = True
        if args.once:
            raise SystemExit(1 if failed else 0)
        time.sleep(max(0, pause))            # wait until the next sweep


if __name__ == "__main__":                   # only runs when started directly, not when imported
    main()
