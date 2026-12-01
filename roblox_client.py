"""Polite client for Roblox's public (unofficial) JSON endpoints.

Read-only: no login, no cookies, no purchasing.
Current version: fixed delay between requests, simple retry. Planned work is listed at the bottom.
"""
import logging                               # log messages instead of print
import time                                  # sleep + timestamps

import requests                              # HTTP library

from config import CFG                       # shared settings

log = logging.getLogger("rbx")               # named logger so messages show where they came from


class RobloxClient:
    CATALOG = "https://catalog.roblox.com/v1/search/items/details"  # catalog search endpoint
    ECONOMY = "https://economy.roblox.com/v1"                        # resale-data lives here

    def __init__(self):
        self.s = requests.Session()          # a Session reuses the connection: faster, fewer handshakes
        self.s.headers["User-Agent"] = (     # say honestly who we are
            f"RobloxDealWatcher/1.0 (personal research project; contact: {CFG.contact})"
        )
        self._last = 0.0                     # time of the previous request

    # ---------------------------------------------------------------- plumbing
    def _throttle(self):
        """Wait so that requests are at least request_delay_s apart."""
        wait = self._last + CFG.request_delay_s - time.time()  # time left until we're allowed again
        if wait > 0:                         # still too soon...
            time.sleep(wait)                 # ...so wait it out
        self._last = time.time()             # remember when this request went out
        # TODO: add random jitter: + random.uniform(0, CFG.request_jitter_s)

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
            if r.status_code == 200:         # success
                return r.json()              # parsed JSON (a dict)
            if r.status_code == 429:         # "too many requests"
                log.warning("429 from %s - waiting 60s", url)
                time.sleep(60)               # TODO: exponential backoff + Retry-After header
                continue
            log.warning("HTTP %s from %s", r.status_code, url)  # 400/404/500 etc.
            return None                      # TODO: retry 5xx errors, give up on 400/404
        return None                          # ran out of tries

    # ---------------------------------------------------------------- endpoints
    def iter_limited_catalog(self, page_size, max_pages):
        """Yield {id, name, lowest} for limited items listed for resale."""
        cursor = None                        # the API pages results with a cursor string
        for _ in range(max_pages):           # never read more than max_pages pages
            params = {"Category": 2, "salesTypeFilter": 2, "Limit": page_size}  # 2 = collectibles; Limit must be 10, 28 or 30
            if cursor:                       # not the first page...
                params["cursor"] = cursor    # ...so ask for the next one
            data = self._get(self.CATALOG, params)
            if not data:                     # request failed or empty
                return                       # stop the generator
            for it in data.get("data", []):  # each item on this page
                restr = it.get("itemRestrictions") or []  # e.g. ["Limited"]
                is_limited = any(x in restr for x in ("Limited", "LimitedUnique", "Collectible"))
                if it.get("itemType") == "Asset" and is_limited:  # only limited assets
                    yield {
                        "id": it["id"],
                        "name": it.get("name", str(it["id"])),
                        "lowest": it.get("lowestPrice") or it.get("lowestResalePrice"),
                    }
            cursor = data.get("nextPageCursor")  # None on the last page
            if not cursor:
                return

    def resale_data(self, asset_id):
        """RAP, sales count, daily price points and daily volume points for one item."""
        return self._get(f"{self.ECONOMY}/assets/{asset_id}/resale-data")


# ======================================================================================
# TODO
#   1. Jitter in _throttle (see the comment there).
#   2. Proper 429 handling: read the Retry-After header; otherwise wait
#      min(900, 30 * 2**attempt). Count consecutive 429s and after 5 raise a custom
#      RateLimited exception so main.py can sleep for 30 minutes.
#   3. Retry 5xx errors with min(120, 10 * 2**attempt); return None straight away on 400/404.
#   4. lowest_resale(asset_id): GET {ECONOMY}/assets/{id}/resellers?limit=10 and return the
#      minimum "price" in data["data"] (None if empty). main.py uses it to re-check a deal
#      is still live just before alerting.
# Note: endpoint shapes can change; check them in the browser's Network tab (F12).
# ======================================================================================
