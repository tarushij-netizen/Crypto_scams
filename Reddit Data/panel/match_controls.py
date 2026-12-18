"""
Option 2 (combined source), step 2: activity rule + matched controls.

Weekly messages per exchange = panel mentions (8 general subreddits, mentions_*.csv.gz)
                             + all messages in its own subreddit (own_weekly_counts.csv, if any).
The two sources never overlap (own subreddits are not in the panel).

Rule (unchanged, approved 9 Dec 2026): >= 30 messages in every one of the 26 full weeks before t0.
Decision 17 Dec 2026: use the combined source, because only 3 cases pass on the panel alone.
The decision was taken after looking at message volume only, before any signal or outcome.

Matching: for each eligible case, the controls are pool exchanges (role = pool) that
  (a) also pass the rule over the SAME 26 weeks, and
  (b) are closest in median weekly volume (absolute difference of log medians).
K = 3 controls per case; a control may serve more than one case (matching with replacement).

Control rules (17 Dec 2026, fixed before any dissent signal was computed):
  (c) control health: an exchange is not a control for a case if it froze customer withdrawals for
      MIN_HALT_DAYS or longer at any time from t0 to 12 months after t0 (list: control_halts.csv);
  (d) volume caliper: the control's median weekly volume is within MAX_RATIO times the case's.

Usage (Windows, from Reddit Data\\panel):  python match_controls.py
Outputs in panel_data\\:  combined_sufficiency.csv, matched_sets.csv
Standard library only.
"""
import csv, glob, gzip, math, os, sys
from datetime import datetime, timedelta

csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))
EXCHANGES_CSV = os.path.join("..", "discovery", "exchanges.csv")
DATA = "panel_data"
OWN = os.path.join(DATA, "own_weekly_counts.csv")
MIN_PER_WEEK, WEEKS, K = 30, 26, 3
MIN_HALT_DAYS = 7        # 0 = any halt counts, however short
MAX_RATIO = 3.0
HALTS = "control_halts.csv"


def load_halts():
    if not os.path.exists(HALTS):
        sys.exit(f"{HALTS} not found. Copy it into this folder first.")
    out = {}
    for r in csv.DictReader(open(HALTS, encoding="utf-8")):
        a, b = datetime.fromisoformat(r["start"]), datetime.fromisoformat(r["end"])
        out.setdefault(r["exchange"], []).append((a, b))
    return out


def halted(name, t0, halts):
    """The first disqualifying halt of this exchange in [t0, t0 + 12 months], or None."""
    a0 = datetime.fromisoformat(t0); a1 = a0.replace(year=a0.year + 1)
    for a, b in halts.get(name, []):
        if (b - a).days >= MIN_HALT_DAYS and a <= a1 and b >= a0:
            return a.strftime("%Y-%m-%d")
    return None


def weeks_before(t0):
    d = datetime.fromisoformat(t0)
    monday = d - timedelta(days=d.weekday())
    return [(monday - timedelta(weeks=i)).strftime("%Y-%m-%d") for i in range(WEEKS, 0, -1)]


def summary(series):
    return dict(ok=sum(v >= MIN_PER_WEEK for v in series), med=sorted(series)[WEEKS // 2],
                mn=min(series), total=sum(series))


def main():
    ex = list(csv.DictReader(open(EXCHANGES_CSV, encoding="utf-8")))
    panel, own = {}, {}
    files = sorted(glob.glob(os.path.join(DATA, "mentions_*.csv.gz")))
    if not files:
        sys.exit("No mentions_*.csv.gz files in panel_data. Run filter_dumps.py first.")
    for f in files:
        print("reading", os.path.basename(f), flush=True)
        with gzip.open(f, "rt", encoding="utf-8", newline="") as g:
            for row in csv.DictReader(g):
                for e in row["exchanges"].split(";"):
                    k = (e, row["week"]); panel[k] = panel.get(k, 0) + 1
    with open(os.path.join(DATA, "panel_weekly_counts.csv"), "w", newline="", encoding="utf-8") as h:
        pw = csv.writer(h); pw.writerow(["exchange", "week", "n"])   # counts only: no text, no authors
        for (e, wk) in sorted(panel): pw.writerow([e, wk, panel[(e, wk)]])
    print("-> panel_data/panel_weekly_counts.csv")
    if os.path.exists(OWN):
        for row in csv.DictReader(open(OWN, encoding="utf-8")):
            k = (row["exchange"], row["week"]); own[k] = own.get(k, 0) + int(row["n"])
        print("reading", os.path.basename(OWN))
    else:
        print("NOTE: own_weekly_counts.csv not found -> panel only. Run own_sub_counts.py first.")

    def series(name, wk, src):
        return [src.get((name, w), 0) for w in wk]

    # 1. activity rule for cases, negatives, lexicon
    rows = []
    for r in ex:
        if not r["t0"]:
            continue
        wk = weeks_before(r["t0"])
        p, o = series(r["exchange"], wk, panel), series(r["exchange"], wk, own)
        s = summary([a + b for a, b in zip(p, o)])
        rows.append(dict(exchange=r["exchange"], role=r["role"], t0=r["t0"],
                         panel_weeks_ge30=summary(p)["ok"], own_weeks_ge30=summary(o)["ok"],
                         combined_weeks_ge30=s["ok"], combined_median=s["med"], combined_min=s["mn"],
                         own_total_26w=sum(o), panel_total_26w=sum(p),
                         passes_activity_rule="Y" if s["ok"] == WEEKS else "N"))
    rows.sort(key=lambda x: (x["role"], -x["combined_weeks_ge30"]))
    with open(os.path.join(DATA, "combined_sufficiency.csv"), "w", newline="", encoding="utf-8") as h:
        w = csv.DictWriter(h, rows[0].keys()); w.writeheader(); w.writerows(rows)
    print(f"\n{'exchange':12s} {'role':9s} {'t0':11s} panel  own  combined  median  min  result")
    for o in rows:
        print(f"{o['exchange']:12s} {o['role']:9s} {o['t0']:11s} {o['panel_weeks_ge30']:4d} {o['own_weeks_ge30']:4d}"
              f"   {o['combined_weeks_ge30']:3d}/26 {o['combined_median']:7d} {o['combined_min']:4d}  "
              f"{'PASS' if o['passes_activity_rule'] == 'Y' else 'fail'}")

    # 2. matched controls for passing cases and negatives
    pool = [r["exchange"] for r in ex if r["role"] == "pool"]
    sets, dropped, halts = [], [], load_halts()
    unknown = set(halts) - set(pool)
    if unknown:
        sys.exit(f"{HALTS}: names not in the control pool: {sorted(unknown)}")
    for c in rows:
        if c["passes_activity_rule"] != "Y" or c["role"] not in ("case", "negative"):
            continue
        wk = weeks_before(c["t0"])
        cand = []
        for name in pool:
            s = summary([a + b for a, b in zip(series(name, wk, panel), series(name, wk, own))])
            if s["ok"] == WEEKS:
                h = halted(name, c["t0"], halts)
                ratio = max(s["med"], c["combined_median"]) / min(s["med"], c["combined_median"])
                if h:
                    dropped.append((c["exchange"], name, f"withdrawals frozen from {h}")); continue
                if ratio > MAX_RATIO:
                    dropped.append((c["exchange"], name, f"volume differs {ratio:.1f}x")); continue
                cand.append((abs(math.log(s["med"]) - math.log(c["combined_median"])), name, s))
        cand.sort()
        for rank, (dist, name, s) in enumerate(cand[:K], 1):
            sets.append(dict(set_id=c["exchange"], case=c["exchange"], role=c["role"], t0=c["t0"],
                             case_median=c["combined_median"], control=name, rank=rank,
                             control_median=s["med"], control_min=s["mn"], log_distance=round(dist, 3),
                             eligible_controls=len(cand)))
        if len(cand) < K:
            sets.append(dict(set_id=c["exchange"], case=c["exchange"], role=c["role"], t0=c["t0"],
                             case_median=c["combined_median"], control=f"ONLY {len(cand)} ELIGIBLE",
                             rank="", control_median="", control_min="", log_distance="",
                             eligible_controls=len(cand)))
    keys = ["set_id", "case", "role", "t0", "case_median", "control", "rank", "control_median",
            "control_min", "log_distance", "eligible_controls"]
    with open(os.path.join(DATA, "matched_sets.csv"), "w", newline="", encoding="utf-8") as h:
        w = csv.DictWriter(h, keys); w.writeheader(); w.writerows(sets)
    print(f"\n{'case':12s} {'median':>6s}  controls (median/week)")
    for c in dict.fromkeys(s["case"] for s in sets):
        ctl = [f"{s['control']} ({s['control_median']})" for s in sets if s["case"] == c]
        med = next(s["case_median"] for s in sets if s["case"] == c)
        print(f"{c:12s} {med:6d}  " + ", ".join(ctl))
    print("\nactive pool exchanges left out by the control rules:")
    for c, name, why in dropped:
        print(f"   {c:12s} {name:12s} {why}")
    print(f"\n-> {os.path.join(DATA, 'combined_sufficiency.csv')}\n-> {os.path.join(DATA, 'matched_sets.csv')}")


if __name__ == "__main__":
    main()
