"""
Option 2 (combined source), step 1b: weekly counts for own subreddits that are NOT in the torrent.

Run after own_sub_counts.py. Every subreddit of own_subreddits.csv that has no rows in
panel_data\\own_weekly_counts.csv is fetched from the Arctic Shift archive (weekly counts only: no
text, no usernames) and added to that file. Existing rows are kept.

Check first: one subreddit that IS in the torrent (Bitstamp) is fetched too and compared with the
dump counts. If the two sources disagree, nothing is written.

Usage (Windows, from Reddit Data\\panel):  python own_sub_counts_api.py
Standard library only. If own_sub_counts.py is run again, run this again afterwards.
"""
import csv, os, sys
from datetime import timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "discovery"))
import discover_subreddits as D

MAPPING, OUT = "own_subreddits.csv", os.path.join("panel_data", "own_weekly_counts.csv")
FIELDS = ["exchange", "subreddit", "kind", "week", "n"]
START, END = "2012-01-01", "2025-01-01"          # same range as own_sub_counts.py
KINDS = {"submissions": "posts", "comments": "comments"}
CHECK_SUB, CHECK_FROM, CHECK_TO = "Bitstamp", "2014-01-01", "2023-01-01"


def fetch(sub, kind):
    """{Monday: count}, or None if the archive did not answer."""
    d = D.get("time_series", {"key": f"r/{sub}/{KINDS[kind]}/count", "precision": "week",
                              "after": START, "before": END})
    if d is None:
        return None
    out = {}
    for t, v in D._parse_series(d).items():
        w = (t - timedelta(days=t.weekday())).strftime("%Y-%m-%d")
        if v and w < END:
            out[w] = out.get(w, 0) + int(v)
    return out


def sources_agree(rows):
    for kind in KINDS:
        dump = {r["week"]: int(r["n"]) for r in rows if r["subreddit"] == CHECK_SUB and r["kind"] == kind
                and CHECK_FROM <= r["week"] < CHECK_TO}
        if not dump:
            sys.exit(f"No dump counts for r/{CHECK_SUB}. Run own_sub_counts.py first.")
        api = fetch(CHECK_SUB, kind)
        if api is None:
            sys.exit("The archive did not answer. Nothing was written; try again later.")
        weeks = set(dump) | {w for w in api if CHECK_FROM <= w < CHECK_TO}
        a, b = sum(dump.values()), sum(api.get(w, 0) for w in weeks)
        diff = sum(abs(dump.get(w, 0) - api.get(w, 0)) for w in weeks) / a
        print(f"   {kind:12s} dump {a:,}  API {b:,}  week-by-week difference {diff:.1%}")
        if diff > 0.10:
            return False
    return True


def main():
    if not os.path.exists(OUT):
        sys.exit(f"{OUT} not found. Run own_sub_counts.py first.")
    rows = list(csv.DictReader(open(OUT, encoding="utf-8")))
    have = {(r["subreddit"], r["kind"]) for r in rows}
    todo = [(r["exchange"], r["subreddit"], k) for r in csv.DictReader(open(MAPPING, encoding="utf-8"))
            for k in KINDS if (r["subreddit"], k) not in have]
    if not todo:
        print("Nothing missing."); return
    print(f"Check on r/{CHECK_SUB} (dump vs API):")
    if not sources_agree(rows):
        sys.exit("\nSTOP: the two sources differ by more than 10%. Nothing was written. Send this output.")
    failed = []
    for ex, sub, kind in todo:
        s = fetch(sub, kind)
        if not s:
            failed.append(f"{sub} {kind}: " + ("no answer" if s is None else "0 messages")); continue
        rows += [dict(exchange=ex, subreddit=sub, kind=kind, week=w, n=s[w]) for w in sorted(s)]
        print(f"{sub} {kind} ({ex}): {sum(s.values()):,} messages, {len(s)} weeks, {min(s)} to {max(s)}", flush=True)
    with open(OUT, "w", newline="", encoding="utf-8") as h:
        w = csv.DictWriter(h, FIELDS); w.writeheader(); w.writerows(rows)
    if failed:
        print("\nSTILL MISSING (run the script again; do not match controls yet):")
        for f in failed: print("  ", f)
    else:
        print("\nAll subreddits have counts.")
    print(f"-> {OUT}")


if __name__ == "__main__":
    main()
