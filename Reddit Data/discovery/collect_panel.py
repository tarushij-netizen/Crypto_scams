"""
Revision Package §4.3-4.4: control selection and data collection for the matched case-control design.

Put this file in "Reddit Data/discovery/" next to discover_subreddits.py (it reuses that file's
archive helpers and cache) and run it from that folder, in order:

    python collect_panel.py --match          # pick controls per case -> control_candidates.csv, matched_sets.csv
    python collect_panel.py --probe          # 2 tiny test calls, prints which fields the archive returns
    python collect_panel.py --collect        # posts + comments for every subreddit in matched_sets.csv (resumable)
    python collect_panel.py --panel          # weekly counts of the reference panel (for log-ratio normalisation)
    python collect_panel.py --weekly         # weekly non-lexicon signals -> weekly_signals.csv
    python collect_panel.py --manifest       # ids-only release file -> release/ids_manifest.csv

--match uses only subreddits that BOTH coders kept (coding_A.xlsx / coding_B.xlsx, plus the
"final" column of discovery_disagreements.csv). Before coding is finished you can add --provisional
to use the auto-rule hint instead; the output is then marked PROVISIONAL and must be re-run later.

Rules applied (fixed before any signal is computed):
  Case enters the analytic set if posts + comments >= 30 in every one of the 26 weeks before t0
  (the rule agreed in Dec 2026). Others are written as "descriptive".
  Control eligibility at the case's t0 (risk-set sampling, Revision Package §4.3):
    C1 size: median weekly posts + comments in the same 26 weeks within a factor of 2 of the case
    C2 exchange age at t0 within +-2 years of the case's age
    C3 earliest kept subreddit created >= 12 months before t0
    C4 language column is exactly EN
    C5 not failed before t0 (an exchange that fails LATER is still eligible: it was at risk on t0);
       a negative-arm exchange is eligible only if its incident is outside the 52 weeks before t0
  The K closest eligible exchanges (by |log size ratio|, then age gap) are picked; reuse across cases allowed.

Collection window per matched set: [Monday of t0 week - 52 weeks, Monday of t0 week).
The first 26 weeks are the baseline (mu, sigma), the last 26 weeks are the evaluation window.
No datum at or after t0 is collected.

Ethics (§4.4.6): usernames are never written to disk. Each author is replaced by a salted hash
(salt in salt.txt, created on first run; keep it private and out of git). Post text is kept only
in raw/ for local scoring; raw/ and salt.txt must not be committed or shared. The release file
holds ids and timestamps only.
"""
import csv, glob, hashlib, hmac, json, math, os, re, secrets, sys, time
from datetime import datetime, timedelta, timezone

import discover_subreddits as ds          # get(), weekly(), window_stats(), utc(), _read_coding(), cache

K_CONTROLS = 3
SIZE_FACTOR = 2.0
AGE_TOL_YEARS = 2
MIN_SUB_MONTHS = 12
WINDOW_WEEKS = 52
RAW = "raw"
PANEL = ["CryptoCurrency", "Bitcoin", "btc", "CryptoMarkets", "ethtrader", "BitcoinMarkets"]
PANEL_AFTER, PANEL_BEFORE = "2013-01-01", "2025-06-01"

# fixed list, decided before collection; extend only before --weekly is first run, and report the count
KNOWN_BOTS = {"automoderator", "remindmebot", "wikitextbot", "sneakpeekbot", "tippr", "changetip",
              "coinfeeds-bot", "tweetposter", "imguralbumbot", "converter-bot", "gifv-bot",
              "savevideo", "stabbot", "timezone_bot", "b0trank", "repostsleuthbot", "image_linker_bot",
              "same_post_bot", "botrights", "goodbot_badbot", "user-activity-bot"}

POST_FIELDS = "id,created_utc,author,title,selftext,score,num_comments,removed_by_category,subreddit"
COMMENT_FIELDS = "id,created_utc,author,body,score,link_id,parent_id,subreddit"


# ---------------------------------------------------------------- helpers
def monday(t):
    return (t - timedelta(days=t.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)

def window(t0):
    end = monday(ds.utc(t0))
    return end - timedelta(weeks=WINDOW_WEEKS), end

def kept_subreddits(provisional=False):
    """{exchange: [subreddit, ...]} for subreddits both coders kept (or adjudicated Y)."""
    a, b = ds._read_coding("coding_A.xlsx"), ds._read_coding("coding_B.xlsx")
    final = {}
    if os.path.exists("discovery_disagreements.csv"):
        for r in csv.DictReader(open("discovery_disagreements.csv", encoding="utf-8")):
            if r.get("final") in ("Y", "N"):
                final[(r["exchange"], r["subreddit"])] = r["final"]
    coded = [k for k in a if a[k] in ("Y", "N") and b.get(k) in ("Y", "N")]
    out = {}
    if coded:
        for k in coded:
            keep = final.get(k) or (a[k] if a[k] == b[k] else None)
            if keep is None:
                print(f"  unresolved disagreement, skipped until adjudicated: {k}")
            elif keep == "Y":
                out.setdefault(k[0], []).append(k[1])
        return out, False
    if not provisional:
        sys.exit("Neither coding sheet has been filled yet. Finish coding_A.xlsx and coding_B.xlsx, "
                 "run --agreement, then run --match again (or add --provisional for a trial run).")
    print("WARNING: no coding yet, using passes_auto_rules = Y as a PROVISIONAL list")
    for r in csv.DictReader(open("candidates_all.csv", encoding="utf-8")):
        if r["passes_auto_rules"] == "Y":
            out.setdefault(r["exchange"], []).append(r["subreddit"])
    return out, True

def combined_series(subs):
    """weekly posts + comments summed over an exchange's kept subreddits."""
    tot = {}
    for s in subs:
        for kind in ("posts", "comments"):
            for t, v in ds.weekly(s, kind).items():
                tot[t] = tot.get(t, 0) + v
    return tot

def sub_created(subs):
    rows = {r["subreddit"]: r for r in csv.DictReader(open("candidates_all.csv", encoding="utf-8"))}
    dates = [ds.utc(rows[s]["created"]) for s in subs if s in rows and rows[s]["created"]]
    return min(dates) if dates else None


# ---------------------------------------------------------------- 1. control matching
def match(provisional=False):
    exchanges = ds.load_exchanges()
    kept, prov = kept_subreddits(provisional)
    info = {e["exchange"]: e for e in exchanges}
    series = {ex: combined_series(subs) for ex, subs in kept.items()}
    cand_rows, sets = [], []
    cases = [e for e in exchanges if e["role"] == "case" and e["exchange"] in kept]
    missing = [e["exchange"] for e in exchanges if e["role"] == "case" and e["exchange"] not in kept]
    if missing:
        print("Cases with no kept subreddit (reported as excluded):", ", ".join(missing))
    for case in sorted(cases, key=lambda e: e["t0"]):
        ex, t0s = case["exchange"], case["t0"]
        t0 = ds.utc(t0s)
        _, weeks_ok, med = ds.window_stats(series[ex], t0s)
        status = "analytic" if weeks_ok == 26 else "descriptive"
        age = t0.year - int(case["founded"])
        print(f"\n== {ex}  t0 {t0s}  activity {weeks_ok}/26 weeks, median {med}/week -> {status}")
        start, end = window(t0s)
        set_id = f"{ex}_{t0s}".replace(" ", "")
        sets.append(dict(set_id=set_id, set_status=status, role="case", exchange=ex,
                         subreddits=";".join(kept[ex]), t0=t0s, window_start=start.date(), window_end=end.date(),
                         size_median_wk=med, size_ratio="", age_years=age))
        if status != "analytic":
            continue
        elig = []
        for cname, subs in kept.items():
            c = info.get(cname)
            if cname == ex or c is None:
                continue
            why = []
            if c["language"] != "EN": why.append("C4 language")
            if c["role"] == "case" and c["t0"] and ds.utc(c["t0"]) <= t0: why.append("C5 failed before t0")
            if c["role"] == "negative" and c["t0"] and start <= ds.utc(c["t0"]) < end: why.append("C5 incident in window")
            if c["role"] == "lexicon": why.append("lexicon stratum")
            cage = t0.year - int(c["founded"])
            if cage < 0: why.append("not founded")
            elif abs(cage - age) > AGE_TOL_YEARS: why.append("C2 age")
            created = sub_created(subs)
            if created is None or (t0 - created).days < MIN_SUB_MONTHS * 30.4: why.append("C3 history")
            _, c_ok, c_med = ds.window_stats(series[cname], t0s)
            ratio = (c_med / med) if med and c_med else 0
            if not (1 / SIZE_FACTOR <= ratio <= SIZE_FACTOR): why.append("C1 size")
            dist = abs(math.log(ratio)) + 0.1 * abs(cage - age) if ratio > 0 else 99
            row = dict(case=ex, case_t0=t0s, case_median_wk=med, control=cname, control_role=c["role"],
                       control_subreddits=";".join(subs), control_median_wk=c_med, size_ratio=round(ratio, 2),
                       case_age=age, control_age=cage, control_weeks_ge30=c_ok,
                       control_fails_later="Y" if c["role"] == "case" else "",
                       eligible="Y" if not why else "N", reasons="; ".join(why), distance=round(dist, 3))
            cand_rows.append(row)
            if not why:
                elig.append(row)
        elig.sort(key=lambda r: (r["distance"], -r["control_weeks_ge30"]))
        picks = elig[:K_CONTROLS]
        for rank, r in enumerate(elig, 1):
            r["rank"] = rank
            r["picked"] = "Y" if r in picks else ""
        print(f"   {len(elig)} eligible controls; picked: " +
              (", ".join(f"{r['control']} (x{r['size_ratio']}, age {r['control_age']})" for r in picks) or "NONE"))
        if len(picks) < 2:
            print("   fewer than 2 controls: this case cannot enter the matched analysis as specified")
        for r in picks:
            sets.append(dict(set_id=set_id, set_status=status, role="control", exchange=r["control"],
                             subreddits=r["control_subreddits"], t0=t0s, window_start=start.date(),
                             window_end=end.date(), size_median_wk=r["control_median_wk"],
                             size_ratio=r["size_ratio"], age_years=r["control_age"]))
    # negative-control arm: own incident date as index date, reported separately
    for e in exchanges:
        if e["role"] == "negative" and e["exchange"] in kept:
            start, end = window(e["t0"])
            _, ok, med = ds.window_stats(series[e["exchange"]], e["t0"])
            sets.append(dict(set_id=f"NEG_{e['exchange']}_{e['t0']}", set_status="negative_arm" if ok == 26 else "descriptive",
                             role="negative", exchange=e["exchange"], subreddits=";".join(kept[e["exchange"]]),
                             t0=e["t0"], window_start=start.date(), window_end=end.date(),
                             size_median_wk=med, size_ratio="", age_years=ds.utc(e["t0"]).year - int(e["founded"])))
    tag = "_PROVISIONAL" if prov else ""
    for name, rows in ((f"control_candidates{tag}.csv", cand_rows), (f"matched_sets{tag}.csv", sets)):
        if not rows: continue
        keys = list(dict.fromkeys(k for r in rows for k in r))
        with open(name, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, keys); w.writeheader(); w.writerows(rows)
        print(f"-> {name} ({len(rows)} rows)")


# ---------------------------------------------------------------- 2. collection
def salt():
    if not os.path.exists("salt.txt"):
        open("salt.txt", "w").write(secrets.token_hex(32))
        print("created salt.txt (private: never commit or share it)")
    return open("salt.txt").read().strip().encode()

def hash_author(name, key):
    if not name or name in ("[deleted]", "[removed]"):
        return ""
    return hmac.new(key, name.lower().encode(), hashlib.sha256).hexdigest()[:16]

def to_record(item, kind, key):
    a = item.get("author") or ""
    text = (item.get("title", "") + "\n" + item.get("selftext", "")) if kind == "posts" else item.get("body", "")
    body_flag = (item.get("selftext") if kind == "posts" else item.get("body")) or ""
    return dict(id=item.get("id"), kind=kind[:-1], subreddit=item.get("subreddit"),
                created_utc=int(float(item.get("created_utc") or 0)), score=item.get("score"),
                num_comments=item.get("num_comments"), link_id=item.get("link_id"), parent_id=item.get("parent_id"),
                removed_by_category=item.get("removed_by_category"),
                text_removed=body_flag.strip() == "[removed]", text_deleted=body_flag.strip() == "[deleted]",
                author_hash=hash_author(a, key), author_deleted=a in ("", "[deleted]"),
                is_known_bot=a.lower() in KNOWN_BOTS, name_ends_bot=bool(re.search(r"bot$", a.lower())),
                text=text)

def fetch(endpoint, params):
    d = ds.get(endpoint, params)
    if d is None and "fields" in params:                # a field name was rejected: try once without the filter
        print("    retrying without the fields filter")
        p = dict(params); p.pop("fields")
        d = ds.get(endpoint, p)
    return (d or {}).get("data") if isinstance(d, dict) else d

def collect_one(sub, kind, start, end, key):
    os.makedirs(RAW, exist_ok=True)
    base = os.path.join(RAW, f"{sub.lower()}_{kind}_{start:%Y%m%d}_{end:%Y%m%d}")
    out, ck = base + ".jsonl", base + ".checkpoint.json"
    state = json.load(open(ck)) if os.path.exists(ck) else {"after": int(start.timestamp()), "done": False, "n": 0}
    if state["done"]:
        print(f"   r/{sub} {kind}: already complete ({state['n']} items)"); return
    seen = set()
    if os.path.exists(out):
        for line in open(out, encoding="utf-8"):
            seen.add(json.loads(line)["id"])
    endpoint, fields = ("posts/search", POST_FIELDS) if kind == "posts" else ("comments/search", COMMENT_FIELDS)
    after, before = state["after"], int(end.timestamp())
    with open(out, "a", encoding="utf-8") as f:
        while True:
            rows = fetch(endpoint, {"subreddit": sub, "after": after, "before": before, "sort": "asc",
                                    "limit": 100, "fields": fields})
            if rows is None:
                print(f"   r/{sub} {kind}: request failed, stopped at {datetime.fromtimestamp(after, timezone.utc):%Y-%m-%d}; "
                      "run --collect again to resume"); return
            new = [r for r in rows if r.get("id") not in seen]
            for r in new:
                rec = to_record(r, kind, key)
                if start.timestamp() <= rec["created_utc"] < before:   # never keep anything at or after t0
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n"); seen.add(rec["id"])
            if not rows:
                state.update(done=True); break
            last = max(int(float(r.get("created_utc") or 0)) for r in rows)
            # step back 1 s so items sharing the last second are not skipped; ids already seen are dropped
            after = last - 1 if (new and last - 1 > after) else last + (0 if new else 1)
            state.update(after=after, n=len(seen)); json.dump(state, open(ck, "w"))
            print(f"   r/{sub} {kind}: {len(seen):7d} items, up to {datetime.fromtimestamp(last, timezone.utc):%Y-%m-%d}", end="\r")
    state.update(n=len(seen)); json.dump(state, open(ck, "w"))
    print(f"   r/{sub} {kind}: {len(seen)} items, complete                       ")

def load_sets():
    f = "matched_sets.csv" if os.path.exists("matched_sets.csv") else "matched_sets_PROVISIONAL.csv"
    if not os.path.exists(f):
        sys.exit("Run --match first.")
    print(f"using {f}")
    return list(csv.DictReader(open(f, encoding="utf-8")))

def collect():
    key = salt()
    jobs = {}
    for r in load_sets():
        start, end = window(r["t0"])
        for s in r["subreddits"].split(";"):
            jobs[(s, start, end)] = r
    print(f"{len(jobs)} subreddit windows to collect")
    for (s, start, end), r in jobs.items():
        print(f"== {r['set_id']} [{r['role']}] r/{s}  {start:%Y-%m-%d} to {end:%Y-%m-%d}")
        for kind in ("posts", "comments"):
            collect_one(s, kind, start, end, key)

def probe():
    a, b = int(datetime(2022, 1, 3, tzinfo=timezone.utc).timestamp()), int(datetime(2022, 1, 4, tzinfo=timezone.utc).timestamp())
    for endpoint, fields in (("posts/search", POST_FIELDS), ("comments/search", COMMENT_FIELDS)):
        # --collect pages with unix timestamps, so the probe uses them too
        rows = fetch(endpoint, {"subreddit": "CelsiusNetwork", "after": a, "before": b,
                                "sort": "asc", "limit": 2, "fields": fields})
        print(endpoint, "->", len(rows or []), "rows; fields returned:", sorted((rows or [{}])[0].keys()))
        if rows:
            print("   created_utc type:", type(rows[0].get("created_utc")).__name__)
    print("No text or usernames printed. If a field you need is missing above, tell Claude.")


# ---------------------------------------------------------------- 3. reference panel
def panel():
    rows = []
    for s in PANEL:
        for kind in ("posts", "comments"):
            d = ds.cached(f"panel_{s.lower()}_{kind}", lambda: ds.get("time_series", {
                "key": f"r/{s}/{kind}/count", "precision": "week", "after": PANEL_AFTER, "before": PANEL_BEFORE}))
            for t, v in ds._parse_series(d).items():
                rows.append(dict(subreddit=s, kind=kind, week=monday(t).date(), count=v))
        print(f"r/{s}: done")
    with open("panel_weekly.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, rows[0].keys()); w.writeheader(); w.writerows(rows)
    print(f"-> panel_weekly.csv ({len(rows)} rows)")


# ---------------------------------------------------------------- 4. weekly signals (no lexicon yet)
def weekly_signals():
    import numpy as np, pandas as pd
    sets = load_sets()
    panel_tot = None
    if os.path.exists("panel_weekly.csv"):
        p = pd.read_csv("panel_weekly.csv", parse_dates=["week"])
        panel_tot = p.groupby("week")["count"].sum()
    out, bots = [], []
    for r in sets:
        start, end = window(r["t0"])
        files = [f for s in r["subreddits"].split(";") for f in
                 glob.glob(os.path.join(RAW, f"{s.lower()}_*_{start:%Y%m%d}_{end:%Y%m%d}.jsonl"))]
        if not files:
            print(f"   no raw data yet for {r['set_id']} {r['exchange']}"); continue
        df = pd.concat([pd.read_json(f, lines=True, dtype={"id": str}, convert_dates=False) for f in files],
                       ignore_index=True).drop_duplicates(["kind", "id"])   # post and comment ids are separate
        bots.append(dict(set_id=r["set_id"], exchange=r["exchange"], items=len(df),
                         known_bot_items=int(df.is_known_bot.sum()), name_ends_bot_items=int(df.name_ends_bot.sum())))
        df = df[~df.is_known_bot]
        df["week"] = pd.to_datetime(df.created_utc, unit="s").dt.to_period("W-SUN").dt.start_time
        weeks = pd.date_range(start.replace(tzinfo=None), end.replace(tzinfo=None) - timedelta(days=1), freq="W-MON")
        first_seen = df[df.author_hash != ""].groupby("author_hash").week.min()
        for i, wk in enumerate(weeks):
            g = df[df.week == wk]
            a = g[g.author_hash != ""].author_hash
            share = a.value_counts(normalize=True)
            lookback_ok = i >= 26
            authors = set(a)
            new = sum(1 for x in authors if first_seen[x] > wk - timedelta(weeks=26)) if lookback_ok else np.nan
            ptot = panel_tot.get(wk, np.nan) if panel_tot is not None else np.nan
            out.append(dict(set_id=r["set_id"], set_status=r["set_status"], role=r["role"], exchange=r["exchange"],
                            t0=r["t0"], week=wk.date(), weeks_to_t0=-(len(weeks) - i),
                            period="baseline" if i < 26 else "evaluation",
                            n_posts=int((g.kind == "post").sum()), n_comments=int((g.kind == "comment").sum()),
                            n_items=len(g), n_removed=int((g.text_removed | g.removed_by_category.notna()).sum()),
                            n_deleted_author=int(g.author_deleted.sum()), unique_authors=len(authors),
                            author_hhi=float((share ** 2).sum()) if len(share) else np.nan,
                            new_author_share=(new / len(authors)) if (lookback_ok and authors) else np.nan,
                            volume_logratio=np.log((len(g) + 1) / (ptot + 1)) if ptot == ptot else np.nan))
    pd.DataFrame(out).to_csv("weekly_signals.csv", index=False)
    pd.DataFrame(bots).to_csv("bot_exclusions.csv", index=False)
    print("-> weekly_signals.csv, bot_exclusions.csv")
    return pd.DataFrame(out)


# ---------------------------------------------------------------- 5. release manifest (ids only)
def manifest():
    os.makedirs("release", exist_ok=True)
    n = 0
    with open(os.path.join("release", "ids_manifest.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f); w.writerow(["set_id", "role", "exchange", "subreddit", "kind", "id", "created_utc"])
        for r in load_sets():
            start, end = window(r["t0"])
            for s in r["subreddits"].split(";"):
                for fn in glob.glob(os.path.join(RAW, f"{s.lower()}_*_{start:%Y%m%d}_{end:%Y%m%d}.jsonl")):
                    for line in open(fn, encoding="utf-8"):
                        x = json.loads(line)
                        w.writerow([r["set_id"], r["role"], r["exchange"], s, x["kind"], x["id"], x["created_utc"]]); n += 1
    print(f"-> release/ids_manifest.csv ({n} ids; no text, no authors)")


if __name__ == "__main__":
    a = sys.argv[1:]
    if "--match" in a: match(provisional="--provisional" in a)
    elif "--probe" in a: probe()
    elif "--collect" in a: collect()
    elif "--panel" in a: panel()
    elif "--weekly" in a: weekly_signals()
    elif "--manifest" in a: manifest()
    else: print(__doc__)
