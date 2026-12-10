"""
Option B probe: can the archive search exchange names inside large general crypto subreddits?

Runs a few small test calls per panel subreddit and prints what worked, how many results came back,
and how long each call took. Counts only; no post text is printed or saved.

Usage (Windows, in the folder that holds this file):
    python panel_probe.py
"""
import json, time, urllib.error, urllib.parse, urllib.request

BASE = "https://arctic-shift.photon-reddit.com/api"
PANEL = ["CryptoCurrency", "Bitcoin", "btc", "CryptoMarkets", "ethtrader",
         "CryptoCurrencies", "BitcoinMarkets", "CryptoIndia"]
KEYWORD = "celsius"
AFTER, BEFORE = "2022-03-01", "2022-04-01"      # one month before the Celsius freeze


def call(endpoint, params):
    url = f"{BASE}/{endpoint}?" + urllib.parse.urlencode(params)
    t = time.time()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "academic-research-exchange-study"})
        with urllib.request.urlopen(req, timeout=120) as r:
            data = json.load(r)
        rows = data.get("data") if isinstance(data, dict) else data
        err = data.get("error") if isinstance(data, dict) else None
        return ("ERROR: " + str(err)) if err else f"ok, {len(rows or [])} rows", time.time() - t
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}: {e.read().decode('utf-8', 'ignore')[:120]}", time.time() - t
    except Exception as e:
        return f"FAILED: {e}", time.time() - t
    finally:
        time.sleep(3)


TESTS = [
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
            print(f"   {name:26s} {result:60s} {secs:5.1f}s")
    print("\nDone. Send a screenshot of everything above.")
