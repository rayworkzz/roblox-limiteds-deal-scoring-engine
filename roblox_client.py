"""Polite client for Roblox's public (unofficial) JSON endpoints.

Read-only: no login, no cookies, no purchasing.
Slow on purpose: a delay plus jitter before every request, and growing pauses on errors.
"""
import logging                               # log messages instead of print
import random                                # jitter
import time                                  # sleep + timestamps

import requests                              # HTTP library

from config import CFG                       # shared settings

log = logging.getLogger("rbx")               # named logger so messages show where they came from


class RateLimited(Exception):
    """Roblox keeps answering 429: stop asking for a while."""


class RobloxClient:
    CATALOG = "https://catalog.roblox.com/v1/search/items/details"  # catalog search endpoint
    DETAILS = "https://catalog.roblox.com/v1/catalog/items"         # one item by asset id
    MARKET = "https://apis.roblox.com/marketplace-sales/v1/item"    # RAP, history, live listings
    # Don't use economy.roblox.com/v1/assets/{id}/resale-data: it still answers, but its data
    # stopped updating in January 2025, so every "deal" it suggests would be against an old RAP.

    def __init__(self):
        self.s = requests.Session()          # a Session reuses the connection: faster, fewer handshakes
        self.s.headers["User-Agent"] = (     # say honestly who we are
            f"RobloxDealWatcher/1.0 (personal research project; contact: {CFG.contact})"
        )
        self._last = 0.0                     # time of the previous request
        self._limited = 0                    # how many 429s in a row
        self._hold = 0.0                     # don't send anything before this time

    # ---------------------------------------------------------------- plumbing
    def _throttle(self):
        """Wait so that requests are at least request_delay_s apart."""
        gap = CFG.request_delay_s + random.uniform(0, CFG.request_jitter_s)  # delay + random extra
        wait = max(self._last + gap, self._hold) - time.time()  # time left until we're allowed again
        if wait > 0:                         # still too soon...
            time.sleep(wait)                 # ...so wait it out
        self._last = time.time()             # remember when this request went out

    @staticmethod
    def _seconds(text, default):
        """A header value as a number of seconds, or the default if it isn't one."""
        try:
            return float(text)
        except (TypeError, ValueError):
            return default

    def _get(self, url, params=None, tries=3):
        """GET a URL and return its JSON, or None if it failed."""
        for attempt in range(tries):         # try a few times before giving up
            self._throttle()                 # respect the delay before every request
            try:
                r = self.s.get(url, params=params, timeout=20)  # timeout so we never hang forever
            except requests.RequestException as exc:  # no internet, DNS failure, timeout...
                log.warning("network error %s (attempt %d)", exc, attempt + 1)
                time.sleep(10)               # short pause, then retry
                continue
            reset = self._seconds(r.headers.get("x-ratelimit-reset"), 0)  # when the allowance refills
            if r.headers.get("x-ratelimit-remaining") == "0":  # allowance used up (about 10 a minute)...
                self._hold = time.time() + min(120, reset) + 1  # ...so wait before the next request
            if r.status_code == 429:         # "too many requests"
                self._limited += 1
                if self._limited >= 5:       # five in a row: give up and let main.py rest
                    self._limited = 0
                    raise RateLimited(url)
                pause = self._seconds(r.headers.get("Retry-After"), reset) or 30 * 2 ** attempt
                pause = min(900, max(1, pause))  # what Roblox asks for, else doubling
                log.warning("429 from %s - waiting %.0fs", url, pause)
                time.sleep(pause)
                continue
            self._limited = 0                # any other answer ends the streak
            if r.status_code == 200:         # success
                try:
                    return r.json()          # parsed JSON (a dict)
                except ValueError:           # a 200 that isn't JSON
                    log.warning("bad JSON from %s", url)
                    return None
            log.warning("HTTP %s from %s", r.status_code, url)
            if r.status_code < 500:          # 400/401/404: asking again won't help
                return None
            time.sleep(min(120, 10 * 2 ** attempt))  # 5xx: Roblox is struggling, back off
        return None                          # ran out of tries

    # ---------------------------------------------------------------- endpoints
    def iter_limited_catalog(self, page_size, max_pages):
        """Yield {id, name, lowest} for limited items listed for resale."""
        cursor = None                        # the API pages results with a cursor string
        for _ in range(max_pages):           # never read more than max_pages pages
            params = {"Category": 1, "salesTypeFilter": 2, "Limit": page_size,  # filter 2 = limiteds only
                      "SortType": 4, "MinPrice": CFG.catalog_min_price}  # sort 4 = cheapest first
            if CFG.catalog_creator_id:       # only items made by this account
                params.update(CreatorTargetId=CFG.catalog_creator_id, CreatorType="User")
            if cursor:                       # not the first page...
                params["cursor"] = cursor    # ...so ask for the next one
            data = self._get(self.CATALOG, params)
            if not data:                     # request failed or empty
                return                       # stop the generator
            for it in data.get("data", []):  # each item on this page
                restr = it.get("itemRestrictions") or []  # e.g. ["Limited"]
                is_limited = any(x in restr for x in ("Limited", "LimitedUnique", "Collectible"))
                if it.get("itemType") == "Asset" and is_limited:  # only limited assets
                    yield self._listing(it)
            cursor = data.get("nextPageCursor")  # None on the last page
            if not cursor:
                return

    def item_details(self, asset_id):
        """{id, name, collectible_id, lowest} for one asset id, or None. Used for the watchlist."""
        it = self._get(f"{self.DETAILS}/{asset_id}/details", {"itemType": "Asset"})
        return self._listing({"id": asset_id, **it}) if it else None

    @staticmethod
    def _listing(it):
        """Pick out the parts of a Roblox item that the bot stores."""
        return {
            "id": it["id"],
            "name": it.get("name", str(it["id"])),
            "collectible_id": it.get("collectibleItemId"),  # the id the MARKET endpoints want
            "lowest": it.get("lowestResalePrice") or it.get("lowestPrice"),
        }

    def resale_data(self, collectible_id):
        """RAP, daily price points and daily volume points, or None."""
        if not collectible_id:
            return None
        data = self._get(f"{self.MARKET}/{collectible_id}/resale-data")
        return data if data and data.get("recentAveragePrice") else None

    def lowest_resale(self, collectible_id):
        """Live check of the cheapest listing. Returns (checked, price).

        (True, 41000)  cheapest copy right now      (True, None)  nobody is selling
        (False, None)  Roblox didn't give a usable answer
        """
        if not collectible_id:
            return False, None
        data = self._get(f"{self.MARKET}/{collectible_id}/resellers", {"limit": 10})
        if not data or not isinstance(data.get("data"), list):
            return False, None
        prices = [x["price"] for x in data["data"] if x.get("price")]
        return True, min(prices) if prices else None
