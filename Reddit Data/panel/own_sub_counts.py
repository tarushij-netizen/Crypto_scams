"""
Option 2 (combined source), step 1: weekly message counts in each exchange's OWN subreddit.

Reads own_subreddits.csv (exchange,subreddit) and streams <subreddit>_submissions.zst and
<subreddit>_comments.zst from the Pushshift/Watchful1 dump folder. Every post and comment in
the exchange's own subreddit counts as a message about that exchange (same as Option A).
Counts only: no text and no usernames are read into the output.

Usage (Windows, from Reddit Data\\panel):
    python own_sub_counts.py --dumps "C:\\path\\to\\subreddits24"
Output: panel_data\\own_weekly_counts.csv  (exchange, subreddit, kind, week, n)
Needs: pip install zstandard
"""
import argparse, csv, io, json, os, sys
from datetime import datetime, timedelta, timezone

import zstandard

MAPPING = "own_subreddits.csv"
OUT = os.path.join("panel_data", "own_weekly_counts.csv")
START, END = datetime(2012, 1, 1, tzinfo=timezone.utc), datetime(2025, 1, 1, tzinfo=timezone.utc)


def week_of(ts):
    d = datetime.fromtimestamp(ts, tz=timezone.utc)
    return (d - timedelta(days=d.weekday())).strftime("%Y-%m-%d")


def stream(path):
    with open(path, "rb") as fh:
        reader = zstandard.ZstdDecompressor(max_window_size=2 ** 31).stream_reader(fh)
        for line in io.TextIOWrapper(reader, encoding="utf-8", errors="replace"):
            if line.strip():
                yield line


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dumps", required=True, help="folder that holds the <sub>_comments.zst files")
    args = ap.parse_args()
    rows = list(csv.DictReader(open(MAPPING, encoding="utf-8")))
    start, end = START.timestamp(), END.timestamp()
    out, missing = [], []
    for r in rows:
        for kind in ("submissions", "comments"):
            path = os.path.join(args.dumps, f"{r['subreddit']}_{kind}.zst")
            if not os.path.exists(path):
                missing.append(os.path.basename(path)); continue
            counts, bad = {}, 0
            print(f"reading {os.path.basename(path)} ({r['exchange']})", flush=True)
            for line in stream(path):
                try:
                    ts = float(json.loads(line)["created_utc"])
                except (ValueError, KeyError, TypeError):
                    bad += 1; continue
                if start <= ts < end:
                    w = week_of(ts); counts[w] = counts.get(w, 0) + 1
            for w in sorted(counts):
                out.append(dict(exchange=r["exchange"], subreddit=r["subreddit"], kind=kind, week=w, n=counts[w]))
            print(f"   {sum(counts.values()):,} messages, {len(counts)} weeks, {bad} unreadable lines")
    os.makedirs("panel_data", exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as h:
        w = csv.DictWriter(h, ["exchange", "subreddit", "kind", "week", "n"]); w.writeheader(); w.writerows(out)
    if missing:
        print("\nNOT FOUND (download these in qBittorrent, or fix the name in own_subreddits.csv):")
        for m in missing: print("  ", m)
    print(f"\n-> {OUT}")


if __name__ == "__main__":
    main()
