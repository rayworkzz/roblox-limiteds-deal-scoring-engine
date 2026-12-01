"""Entry point.   python main.py --once --dry-run   (one sweep, print alerts instead of posting)

Current version: a simple sweep. Planned work is listed at the bottom.
"""
import argparse                              # command-line flags
import logging
import time

from config import CFG
from models import assess, simple_score, tier_for
from notifier import build_embed, send_embed
from roblox_client import RobloxClient
from storage import Store

log = logging.getLogger("bot")


def evaluate(store, aid, dry_run):
    """Run the model on one item and alert if it's a deal. Returns True if alerted."""
    item = store.item(aid)                   # latest stored row for this item
    if not item or not item["rap"] or not item["lowest"]:
        return False                         # missing data - can't judge it
    if item["rap"] < CFG.min_rap:
        return False                         # too cheap to care about
    days, prices, vols = store.series(aid)   # daily history from SQLite
    a = assess(item["rap"], item["lowest"], CFG.base_deal_pct, days, prices, vols)
    if a["deal_pct"] < a["threshold"]:       # discount smaller than this item needs
        return False
    score = simple_score(a)                  # TODO: DealNet().score(a)
    tier, colour = tier_for(score)           # score -> colour tier
    sent = send_embed(build_embed(item, a, tier, colour, score), dry_run)
    if sent:
        log.info("ALERT %s %s %.1f%% (needed %.1f%%)", aid, tier, a["deal_pct"], a["threshold"])
    return sent


def sweep(client, store, dry_run):
    """One pass: catalog scan -> RAP refresh -> evaluate."""
    n = 0
    for it in client.iter_limited_catalog(CFG.catalog_page_size, CFG.max_catalog_pages):  # stage 1
        store.upsert_listing(it["id"], it["name"], it["lowest"])  # save lowest listing price
        n += 1
    store.commit()
    log.info("catalog scan saw %d listings", n)

    ids = store.all_ids()[: CFG.max_rap_lookups_per_sweep]  # stage 2 - TODO: store.rap_due(...)
    for aid in ids:
        data = client.resale_data(aid)       # RAP + history for this item
        if data:
            store.save_resale(aid, data)
    store.commit()

    for aid in store.all_ids():              # stage 3 - TODO: store.candidates(...) only
        evaluate(store, aid, dry_run)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="run a single sweep then exit")
    ap.add_argument("--dry-run", action="store_true", help="print embeds instead of posting")
    args = ap.parse_args()                   # args.once / args.dry_run are True or False

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not args.dry_run and not (CFG.discord_token and CFG.discord_channel_id):
        raise SystemExit("Set DISCORD_BOT_TOKEN and DISCORD_CHANNEL_ID in .env (or use --dry-run)")

    store, client = Store(CFG.db_path), RobloxClient()
    while True:
        try:
            sweep(client, store, args.dry_run)
        except Exception:                    # never let one bad sweep kill the bot
            log.exception("sweep failed")
        if args.once:
            break
        time.sleep(CFG.scan_interval_min * 60)  # wait until the next sweep


if __name__ == "__main__":                   # only runs when started directly, not when imported
    main()


# ======================================================================================
# TODO - turn this into the full three-stage funnel
#   1. Stage 2: use store.rap_due(...) instead of "first N ids".
#   2. Stage 3: only evaluate store.candidates(sweep_start, CFG.min_rap, CFG.base_deal_pct*0.7).
#      0.7 works because the factor can't go below ~0.74, so nothing under that can qualify.
#   3. Before alerting: refresh RAP if older than candidate_rap_max_age_h, skip items alerted
#      within alert_cooldown_h, re-check the live price with client.lowest_resale(), re-assess.
#   4. Record each alert with store.record_alert(...).
#   5. Load extra ids from watchlist.txt.
#   6. Run loop: random +/-60 s on the pause, catch RateLimited -> sleep 30 min,
#      handle SIGINT/SIGTERM for a clean stop, RotatingFileHandler for bot.log.
# Learn: Python docs for argparse, logging, signal.
# ======================================================================================
