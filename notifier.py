"""Discord alerts via the REST API with a bot token.

Planned work is listed at the bottom.
"""
import json                                  # pretty-print embeds in dry-run mode
import logging
from datetime import datetime, timezone      # embed timestamp

import requests                              # HTTP POST to Discord

from config import CFG

log = logging.getLogger("discord")
API = "https://discord.com/api/v10"          # Discord REST API base URL


def build_embed(item, a, tier_name, colour, score):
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
    # TODO: if a["lf"] exists, add a "Long-term" field (MACD %, RSI, daily vol %, sales/day)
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
    }
    url = f"{API}/channels/{CFG.discord_channel_id}/messages"  # "send message" endpoint
    r = requests.post(url, headers=headers, json={"embeds": [embed]}, timeout=15)
    if r.status_code >= 400:                 # 401 bad token, 403 no permission, 429 rate limit...
        log.error("Discord %s: %s", r.status_code, r.text[:300])
        return False                         # TODO: on 429 wait r.json()["retry_after"] and retry (max 3)
    return True


# ======================================================================================
# TODO
#   1. "Long-term" field in build_embed (see the comment there).
#   2. Retry on 429 in send_embed: sleep(retry_after + 0.5), up to 3 attempts.
#   3. Add a User-Agent header: "DiscordBot (https://github.com/rayworkzz, 1.0)".
# Learn: Discord developer docs -> "Embed Object" and "Create Message".
# ======================================================================================
