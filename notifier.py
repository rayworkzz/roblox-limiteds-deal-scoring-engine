"""Discord alerts via the REST API with a bot token."""
import json                                  # pretty-print embeds in dry-run mode
import logging
import time                                  # waiting out rate limits
from datetime import datetime, timezone      # embed timestamp

import requests                              # HTTP POST to Discord

from config import CFG

log = logging.getLogger("discord")
API = "https://discord.com/api/v10"          # Discord REST API base URL


def build_embed(item, a, tier_name, colour, score, live_checked=True):
    """Turn one assessed deal into a Discord embed (a dict Discord understands)."""
    s = a["short"]                           # short-term trend numbers
    url = f"https://www.roblox.com/catalog/{item['asset_id']}"  # link to the item page
    fields = [                               # each field is a small labelled box in the embed
        {"name": "Current price", "value": f"{a['price']:,.0f} R$", "inline": True},  # 41,000 R$
        {"name": "RAP", "value": f"{a['rap']:,.0f} R$", "inline": True},
        {"name": "Deal", "value": f"**{a['deal_pct']:.1f}% off**", "inline": True},     # bold
        {"name": "Rating", "value": f"{a['perf']:.1f}/10 - {a['label']}", "inline": True},
        {"name": "Threshold maths",          # shows why this counted as a deal
         "value": f"{a['base_pct']:.0f}% x {a['factor']:.2f} = {a['threshold']:.1f}%", "inline": True},
        {"name": "Deal grade", "value": f"{tier_name} ({score:.0f}/100)", "inline": True},
        {"name": "Last 5 sales",
         "value": f"{s['slope_pct']:+.2f}%/sale, avg {s['drop_pct']:+.1f}% vs prior RAP", "inline": False},
        {"name": "Link", "value": url, "inline": False},
    ]
    lf = a["lf"]
    if lf:                                   # only with 30+ days of history
        fields.insert(-1, {"name": "Long-term", "inline": False,
                           "value": f"MACD {100 * lf['macd']:+.1f}%, RSI {lf['rsi']:.0f}, "
                                    f"volatility {100 * lf['vol']:.1f}%/day, {lf['avg_vol']:.1f} sales/day"})
    if not live_checked:                     # Roblox refused the last-second price check
        fields.insert(-1, {"name": "Note", "inline": False,
                           "value": "Live price could not be re-checked; it may be a few minutes old."})
    return {
        "title": f"{tier_name} deal: {item.get('name') or item['asset_id']}"[:250],  # Discord max 256
        "url": url,                          # makes the title clickable
        "color": colour,                     # sidebar colour = tier
        "fields": fields,
        "footer": {"text": "Alert only - verify before buying. Not financial advice."},
        "timestamp": datetime.now(timezone.utc).isoformat(),  # Discord shows it in local time
    }


def send_embed(embed, dry_run=False):
    """Post the embed. Returns True if it went through (or was printed in dry-run)."""
    if dry_run:                              # testing: print instead of posting
        print(json.dumps(embed, indent=2))
        return True
    headers = {
        "Authorization": f"Bot {CFG.discord_token}",  # "Bot " prefix is required by Discord
        "Content-Type": "application/json",
        "User-Agent": "DiscordBot (https://github.com/rayworkzz, 1.0)",  # format Discord asks for
    }
    url = f"{API}/channels/{CFG.discord_channel_id}/messages"  # "send message" endpoint
    for _ in range(3):                       # up to 3 attempts
        try:
            r = requests.post(url, headers=headers, json={"embeds": [embed]}, timeout=15)
        except requests.RequestException as exc:  # no internet, timeout...
            log.error("Discord network error: %s", type(exc).__name__)
            return False
        if r.status_code == 429:             # rate limited: Discord says how long to wait
            try:
                wait = float(r.json()["retry_after"])
            except (ValueError, KeyError, TypeError):
                wait = 5.0                   # no usable answer, so pick something sensible
            time.sleep(min(wait, 60) + 0.5)
            continue
        if r.status_code >= 400:             # 401 bad token, 403 no permission...
            log.error("Discord %s: %s", r.status_code, r.text[:300])
            return False
        return True
    log.error("Discord still rate limiting after 3 attempts")
    return False
