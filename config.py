"""Central configuration. Secrets come from .env - never hard-code them."""
import os                                   # os.getenv reads environment variables
from dataclasses import dataclass           # dataclass gives a tidy settings object with defaults

try:                                        # python-dotenv is optional (tests run without it)
    from dotenv import load_dotenv          # reads KEY=value lines from a .env file
    load_dotenv()                           # copies them into the environment so os.getenv sees them
except ImportError:                         # if the package isn't installed...
    pass                                    # ...just carry on with whatever is already in the environment


@dataclass(frozen=True)                     # frozen = settings can't be changed by accident at runtime
class Config:
    # ---- secrets / identity (set these in .env) ----
    discord_token: str = os.getenv("DISCORD_BOT_TOKEN", "")              # bot token; empty = not set
    discord_channel_id: str = os.getenv("DISCORD_CHANNEL_ID", "")        # channel the alerts go to
    contact: str = os.getenv("CONTACT_EMAIL", "set-CONTACT_EMAIL-in-.env")  # put in the User-Agent header
    db_path: str = os.getenv("DB_PATH", "roblox_bot.db")                 # SQLite file location

    # ---- deal rules ----
    min_rap: int = 50_000                   # ignore items whose RAP is below 50k R$
    base_deal_pct: float = 25.0             # base discount needed, before the performance factor scales it
    alert_cooldown_h: float = 6.0           # don't alert the same item twice within 6 hours

    # ---- politeness / scheduling ----
    scan_interval_min: float = 60.0         # wait about an hour between full sweeps
    request_delay_s: float = 2.0            # at least 2 s between any two HTTP requests
    request_jitter_s: float = 1.5           # plus up to 1.5 s random extra, so timing isn't robotic
    catalog_min_price: int = 15_000         # skip cheaper listings (15k = 70% off a 50k item)
    catalog_creator_id: int = 1             # 1 = made by Roblox; 0 = also scan player-made limiteds
    catalog_page_size: int = 30             # items per catalog page (Roblox allows 10, 28 or 30)
    max_catalog_pages: int = 60             # stop after this many pages per sweep
    max_rap_lookups_per_sweep: int = 150    # budget for stage 2 (RAP refresh) each sweep
    rap_refresh_h: float = 12.0             # refresh RAP/history for tracked items every 12 h
    low_rap_recheck_h: float = 48.0         # items below min_rap are only re-checked every 48 h
    candidate_rap_max_age_h: float = 1.0    # a candidate's RAP must be < 1 h old before alerting
    rate_limit_rest_min: float = 30.0       # pause this long if Roblox keeps answering 429
    watchlist_file: str = "watchlist.txt"   # optional extra asset IDs, one per line


CFG = Config()                              # one shared instance: other files do `from config import CFG`


# ======================================================================================
# HOW THIS FILE WORKS
# --------------------------------------------------------------------------------------
# Every tunable number lives here, so changing behaviour never means hunting through
# the other files.
#
# 1. Secrets (Discord token, channel ID, contact email) are read from environment
#    variables. load_dotenv() fills those from a local .env file, which is listed in
#    .gitignore so it never reaches GitHub. .env.example shows the format.
#
# 2. os.getenv(name, default) returns the variable if set, otherwise the default.
#    Note these defaults are evaluated once, when the class is defined (at import time),
#    which is why load_dotenv() must run above the class.
#
# 3. The settings are grouped into:
#      - deal rules: which items qualify and how big a discount is needed
#      - politeness: how slowly we hit Roblox's API (2 s + jitter between requests,
#        hourly sweeps, a cap on lookups per sweep) so we stay low-volume
#
# 4. frozen=True makes the object read-only: CFG.min_rap = 1 would raise an error,
#    so no other module can quietly change a setting mid-run.
#
# 5. CFG is created once and imported everywhere else.
# ======================================================================================
