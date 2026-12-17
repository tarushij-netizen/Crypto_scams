"""
Option B: activity check for the panel data (same rule as Option A).

For every exchange with a t0 in exchanges.csv (cases, negative arm), counts how many panel messages
(posts + comments, all 8 subreddits together) named it in each of the 26 full weeks before t0.
Rule (approved 9 Dec 2026): at least 30 messages in every one of the 26 weeks.

Counts only; no text is printed. Standard library only (no pandas needed).

Usage (Windows, from Reddit Data\\panel, after filter_dumps.py):
    python panel_sufficiency.py
Output: panel_data\\panel_sufficiency.csv
"""
import csv, glob, gzip, os, sys
from datetime import datetime, timedelta

csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))
EXCHANGES_CSV = os.path.join("..", "discovery", "exchanges.csv")
DATA = "panel_data"
MIN_PER_WEEK, WEEKS = 30, 26


def weeks_before(t0):
    d = datetime.fromisoformat(t0)
    monday = d - timedelta(days=d.weekday())
    return [(monday - timedelta(weeks=i)).strftime("%Y-%m-%d") for i in range(WEEKS, 0, -1)]


def main():
    ex = [r for r in csv.DictReader(open(EXCHANGES_CSV, encoding="utf-8")) if r["t0"]]
    counts = {}                                      # (exchange, week) -> messages
    files = sorted(glob.glob(os.path.join(DATA, "mentions_*.csv.gz")))
    if not files:
        sys.exit("No mentions_*.csv.gz files in panel_data. Run filter_dumps.py first.")
    for f in files:
        print("reading", os.path.basename(f))
        with gzip.open(f, "rt", encoding="utf-8", newline="") as g:
            for row in csv.DictReader(g):
                for e in row["exchanges"].split(";"):
                    k = (e, row["week"])
                    counts[k] = counts.get(k, 0) + 1
    out = []
    for r in ex:
        wk = weeks_before(r["t0"])
        series = [counts.get((r["exchange"], w), 0) for w in wk]
        ok = sum(v >= MIN_PER_WEEK for v in series)
        med = sorted(series)[WEEKS // 2]
        out.append(dict(exchange=r["exchange"], role=r["role"], t0=r["t0"],
                        weeks_ge30_of_26=ok, median_per_week=med, min_week=min(series),
                        total_26_weeks=sum(series), passes_activity_rule="Y" if ok == WEEKS else "N"))
    out.sort(key=lambda x: (x["role"], -x["weeks_ge30_of_26"]))
    with open(os.path.join(DATA, "panel_sufficiency.csv"), "w", newline="", encoding="utf-8") as h:
        w = csv.DictWriter(h, out[0].keys()); w.writeheader(); w.writerows(out)
    print(f"\n{'exchange':12s} {'role':9s} {'t0':11s} weeks>=30  median  min  result")
    for o in out:
        print(f"{o['exchange']:12s} {o['role']:9s} {o['t0']:11s} {o['weeks_ge30_of_26']:5d}/26 "
              f"{o['median_per_week']:7d} {o['min_week']:4d}  {'PASS' if o['passes_activity_rule'] == 'Y' else 'fail'}")
    print(f"\n-> {os.path.join(DATA, 'panel_sufficiency.csv')}")


if __name__ == "__main__":
    main()
