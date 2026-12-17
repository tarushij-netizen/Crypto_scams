"""
Option B probe: can the archive search exchange names inside large general crypto subreddits?

Runs a few small test calls per panel subreddit and prints what worked, how many results came back,
and how long each call took. Counts only; no post text is printed or saved.

Usage (Windows, in the folder that holds this file):
    python panel_probe.py
"""
import json, time, urllib.error, urllib.parse, urllib.request

BASE = "https://arctic-shift.photon-reddit.com/api"
PANEL = ["CryptoCurrency", "Bitcoin", "CryptoMarkets", "ethtrader", "CryptoCurrencies"]   # the ones that failed
KEYWORD = "celsius"
AFTER, BEFORE = "2022-03-01", "2022-04-01"      # one month before the Celsius freeze
WEEK_AFTER, WEEK_BEFORE = "2022-03-01", "2022-03-08"


WAITS = [30, 60, 120, 240]      # on "Timeout. Maybe slow down a bit": wait and retry, as in discovery


def call(endpoint, params):
    url = f"{BASE}/{endpoint}?" + urllib.parse.urlencode(params)
    t = time.time()
    for attempt in range(len(WAITS) + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "academic-research-exchange-study"})
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.load(r)
            time.sleep(3)
            rows = data.get("data") if isinstance(data, dict) else data
            note = f" (after {attempt} retries)" if attempt else ""
            return f"ok, {len(rows or [])} rows{note}", time.time() - t
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")[:80]
            if e.code in (422, 429) and attempt < len(WAITS):
                print(f"      busy, waiting {WAITS[attempt]}s ...")
                time.sleep(WAITS[attempt]); continue
            time.sleep(3)
            return f"GAVE UP after {attempt} retries: HTTP {e.code} {body}", time.time() - t
        except Exception as e:
            time.sleep(3)
            return f"FAILED: {e}", time.time() - t


TESTS = [
    ("comments, search, 1 week",  "comments/search",
     lambda s: {"subreddit": s, "body": KEYWORD, "after": WEEK_AFTER, "before": WEEK_BEFORE, "limit": 100, "fields": "id,created_utc"}),
    ("comments, keyword search",  "comments/search",
     lambda s: {"subreddit": s, "body": KEYWORD, "after": AFTER, "before": BEFORE, "limit": 100, "fields": "id,created_utc"}),
    ("posts, keyword search",     "posts/search",
     lambda s: {"subreddit": s, "query": KEYWORD, "after": AFTER, "before": BEFORE, "limit": 100, "fields": "id,created_utc"}),
    ("comments, weekly counts",   "comments/search/aggregate",
     lambda s: {"subreddit": s, "body": KEYWORD, "after": AFTER, "before": BEFORE, "aggregate": "created_utc", "frequency": "week"}),
    ("posts, weekly counts",      "posts/search/aggregate",
     lambda s: {"subreddit": s, "query": KEYWORD, "after": AFTER, "before": BEFORE, "aggregate": "created_utc", "frequency": "week"}),
]

if __name__ == "__main__":
    print(f"Keyword '{KEYWORD}', {AFTER} to {BEFORE}\n")
    for sub in PANEL:
        print(f"r/{sub}")
        for name, endpoint, params in TESTS:
            result, secs = call(endpoint, params(sub))
            print(f"   {name:26s} {result:70s} {secs:6.1f}s")
    print("\nDone. Send a screenshot of everything above.")
