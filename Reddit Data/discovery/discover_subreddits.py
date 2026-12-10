"""
Step 4.4.1 of the Revision Package: blind, reproducible subreddit discovery.

The script sees only names, dates, descriptions and counts. It never shows post text,
so candidates cannot be judged by how alarming their content looks.

Usage (in the folder with exchanges.csv):
    python3 discover_subreddits.py --probe        # 3 test calls, prints raw answers
    python3 discover_subreddits.py                # full run (resumable, ~1-2 h)
    python3 discover_subreddits.py --sheets       # rebuild the coder sheets from the cache
    python3 discover_subreddits.py --agreement coding_A.xlsx coding_B.xlsx
"""
import csv, json, os, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

BASE = "https://arctic-shift.photon-reddit.com/api"
CACHE = "discovery_cache"
PAUSE = 3.0
TS_AFTER, TS_BEFORE = "2011-01-01", "2025-06-01"   # extended to cover WazirX (t0 2024)
POOL_SAMPLE_YEARS = range(2016, 2024)

def utc(s): return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)

def get(endpoint, params, tries=6):
    url = f"{BASE}/{endpoint}?" + urllib.parse.urlencode(params)
    wait = PAUSE
    for _ in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "academic-research-exchange-study"})
            with urllib.request.urlopen(req, timeout=90) as r:
                data = json.load(r)
            time.sleep(PAUSE)
            if isinstance(data, dict) and data.get("error"):
                raise RuntimeError(data["error"])
            return data
        except urllib.error.HTTPError as e:
            if e.code == 429:                      # rate limited: wait as the server asks
                reset = int(e.headers.get("X-RateLimit-Reset", "60") or 60)
                print(f"    rate limited, waiting {reset}s"); time.sleep(reset + 1); continue
            if e.code == 422:                      # "Timeout. Maybe slow down a bit": back off and retry
                wait = max(wait, 30)
                print(f"    server busy, waiting {wait:.0f}s"); time.sleep(wait); wait = min(wait * 2, 600); continue
            if 400 <= e.code < 500:                # request rejected: retrying cannot help
                body = e.read().decode("utf-8", "ignore")[:300]
                print(f"    REJECTED ({e.code}): {body}\n    {url}"); time.sleep(PAUSE); return None
            print(f"    retry in {wait:.0f}s: {e}"); time.sleep(wait); wait = min(wait * 2, 300)
        except Exception as e:
            print(f"    retry in {wait:.0f}s: {e}"); time.sleep(wait); wait = min(wait * 2, 300)
    print(f"    GAVE UP: {url}"); return None

def cached(name, fn):
    os.makedirs(CACHE, exist_ok=True)
    p = os.path.join(CACHE, name + ".json")
    if os.path.exists(p):
        return json.load(open(p))
    v = fn()
    if v is not None:
        json.dump(v, open(p, "w"))
    return v

def load_exchanges():
    return list(csv.DictReader(open("exchanges.csv", encoding="utf-8")))

# ---------- 1. candidate subreddits by name prefix (archive keeps deleted/banned subs too)
def candidates(ex):
    out = {}
    for v in ex["variants"].split(";"):
        v = v.strip()
        if v.startswith("="):                      # "=name": look up this exact subreddit as well
            key, params = f"exact_{v[1:].lower()}", {"subreddit": v[1:]}
        else:                                      # prefix search is case-insensitive (see probe)
            key, params = f"subs_{v.lower()}", {"subreddit_prefix": v.lower()}
        params.update({"limit": 100, "over18": "false",   # NSFW subreddits are never candidates
                       "fields": "display_name,subscribers,created_utc,public_description"})
        d = cached(key, lambda: get("subreddits/search", params))
        if True:
            for s in (d or {}).get("data", []):
                out[s["display_name"].lower()] = s
    return list(out.values())

# ---------- 2. weekly post counts for a subreddit (one call, whole period)
def weekly(sub, kind="posts"):
    base = f"ts_{sub.lower()}" + ("" if kind == "posts" else f"_{kind}")
    old = os.path.join(CACHE, base + ".json")
    if os.path.exists(old):                     # series cached before the range was extended to 2025
        prev = _parse_series(json.load(open(old)))
        if sum(prev.values()) < 50:             # too small to matter: reuse it instead of re-downloading
            return prev
    d = cached(base + "_to2025", lambda: get("time_series", {
        "key": f"r/{sub}/{kind}/count", "precision": "week", "after": TS_AFTER, "before": TS_BEFORE}))
    return _parse_series(d)

def _parse_series(d):
    rows = d.get("data", d) if isinstance(d, dict) else (d or [])
    out = {}
    for r in rows if isinstance(rows, list) else []:
        t = r.get("date") or r.get("time") or r.get("created_utc") or r.get("t")
        v = r.get("value", r.get("count", r.get("v", 0)))
        if t is None: continue
        t = datetime.fromtimestamp(int(t), tz=timezone.utc) if str(t).isdigit() else utc(str(t)[:10])
        out[t] = (out.get(t, 0) + (v or 0))
    return out   # {week_start: posts}

def window_stats(ws, t0):
    t0 = utc(t0)
    monday = (t0 - timedelta(days=t0.weekday())).replace(hour=0, minute=0, second=0)
    pre52 = sum(v for t, v in ws.items() if monday - timedelta(weeks=52) <= t < monday)
    # the archive omits weeks with no posts, so walk all 26 full weeks before t0 and count gaps as 0
    w26 = [ws.get(monday - timedelta(weeks=i), 0) for i in range(1, 27)]
    weeks_ok = sum(1 for v in w26 if v >= 30)
    w26_sorted = sorted(w26) if w26 else [0]
    return pre52, weeks_ok, w26_sorted[len(w26_sorted) // 2]

# ---------- 3. share of sampled posts that name the exchange (counts only, no text kept)
def mention_share(sub, variants, points):
    hit = n = 0
    for pt in points:
        d = cached(f"sample_{sub.lower()}_{pt[:10]}", lambda: get("posts/search", {
            "subreddit": sub, "after": pt, "sort": "asc", "limit": 100, "fields": "title,selftext"}))
        for p in (d or {}).get("data", []):
            txt = (p.get("title", "") + " " + p.get("selftext", "")).lower()
            n += 1; hit += any(v in txt for v in variants)
    return (hit / n if n else None), n

def run():
    rows = []
    for ex in load_exchanges():
        if ex["role"] == "lexicon":               # stratum B uses the existing labelled data, no own subreddit needed
            continue
        variants = set()
        for v in ex["variants"].split(";"):
            v = v.strip().lstrip("=").lower()
            variants |= {v, v.replace("_", " "), v.replace("_", "."), v.replace("_", "")}
        variants |= {ex["exchange"].lower()}
        cands = candidates(ex)
        print(f"== {ex['exchange']} ({ex['role']}): {len(cands)} candidate subreddits")
        for s in cands:
            sub = s["display_name"]
            created = datetime.fromtimestamp(int(s.get("created_utc") or 0), tz=timezone.utc)
            ws = weekly(sub)
            total = sum(ws.values())
            if total < 50:                       # cannot pass rule (2); skip expensive sampling
                pre52 = weeks_ok = med = None; share, n = None, 0
            elif ex["t0"]:
                t0 = utc(ex["t0"])
                pre52, weeks_ok, med = window_stats(ws, ex["t0"])
                pts = [(t0 - timedelta(weeks=52 - 10 * i)).strftime("%Y-%m-%d") for i in range(5)]
                share, n = mention_share(sub, variants, pts)
            else:
                pre52 = weeks_ok = med = None
                share, n = mention_share(sub, variants, [f"{y}-06-01" for y in POOL_SAMPLE_YEARS])
            months_before = round((utc(ex["t0"]) - created).days / 30.4, 1) if ex["t0"] else None
            # agreed rule (Dec 2026): the name or description identifies the exchange, at least 25% of
            # sampled posts name it, and the subreddit existed at least 12 months before t0
            names = {v.replace(" ", "").replace(".", "") for v in variants}
            ident = any(v and (v in sub.lower() or v in (s.get("public_description") or "").lower().replace(" ", "").replace(".", ""))
                        for v in names)
            auto = (total >= 50 and ident and share is not None and share >= 0.25 and
                    (months_before is None or months_before >= 12))
            rows.append(dict(exchange=ex["exchange"], role=ex["role"], t0=ex["t0"], subreddit=sub,
                             created=created.date().isoformat(), months_before_t0=months_before,
                             subscribers_now=s.get("subscribers"), posts_total_archive=total,
                             posts_52w_before_t0=pre52, weeks_ge30_of_26=weeks_ok, median_posts_week_26w=med,
                             mention_share=None if share is None else round(share, 2), mention_sample_n=n,
                             passes_auto_rules="Y" if auto else "N",
                             description=(s.get("public_description") or "")[:300]))
            print(f"   r/{sub:24s} total={total:6d} share={rows[-1]['mention_share']} auto={rows[-1]['passes_auto_rules']}")
    with open("candidates_all.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, rows[0].keys()); w.writeheader(); w.writerows(rows)
    print(f"\n{len(rows)} candidates -> candidates_all.csv")

def sheets():
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.worksheet.datavalidation import DataValidation
    rows = list(csv.DictReader(open("candidates_all.csv", encoding="utf-8")))
    rows = [r for r in rows if int(float(r["posts_total_archive"] or 0)) >= 50]
    allrows = rows
    for coder in ("A", "B"):
        target = f"coding_{coder}.xlsx"
        rows = allrows
        if os.path.exists(target):               # keep existing coding; put only new candidates in a second sheet
            done = set(_read_coding(target, keep_blank=True))
            rows = [r for r in allrows if (r["exchange"], r["subreddit"]) not in done]
            target = f"coding_{coder}_new.xlsx"
            if not rows:
                print(f"{coder}: no new candidates"); continue
        wb = Workbook(); ws = wb.active; ws.title = "Candidates"
        cols = list(rows[0].keys()) + ["keep (Y/N)", "reason"]
        for j, c in enumerate(cols, 1):
            cell = ws.cell(1, j, c); cell.font = Font(name="Arial", bold=True)
            cell.fill = PatternFill("solid", fgColor="D9D9D9"); cell.alignment = Alignment(wrap_text=True)
        for i, r in enumerate(rows, 2):
            for j, c in enumerate(cols, 1):
                cell = ws.cell(i, j, r.get(c)); cell.font = Font(name="Arial")
                if c in ("keep (Y/N)", "reason"): cell.fill = PatternFill("solid", fgColor="FFF2CC")
        dv = DataValidation(type="list", formula1='"Y,N"', allow_blank=True); ws.add_data_validation(dv)
        dv.add(f"{chr(64 + len(cols) - 1)}2:{chr(64 + len(cols) - 1)}{len(rows) + 1}")
        ws.freeze_panes = "E2"
        g = wb.create_sheet("Guide", 0)
        for i, line in enumerate([
            f"Subreddit discovery coding sheet - Coder {coder}",
            "Question for every row: is this subreddit the exchange's OWN community (keep = Y),",
            "rather than a generic trading subreddit, a different thing with the same name, or a dead/empty sub (keep = N)?",
            "Use only the name, description and counts shown. Do not open the subreddit or read its posts.",
            "Write a short reason for every N (e.g. 'generic trading', 'unrelated: temperature', 'fan/meme sub').",
            "If two subreddits are both the exchange's community, keep both.",
            "Code independently; do not compare with the other coder until both are done.",
            "Column passes_auto_rules = Y means: >= 50 posts, the name or description identifies the exchange,",
            ">= 25% of sampled posts name it, and the subreddit existed >= 12 months before t0. A hint, not the decision."], 1):
            g.cell(i, 1, line).font = Font(name="Arial", bold=(i == 1))
        g.column_dimensions["A"].width = 120
        wb.save(target)
        print(f"{coder}: {len(rows)} candidates -> {target}")

def _read_coding(f, keep_blank=False):
    from openpyxl import load_workbook
    out = {}
    for path in (f, f.replace(".xlsx", "_new.xlsx")):   # the main sheet plus any later additions
        if not os.path.exists(path): continue
        ws = load_workbook(path, data_only=True)["Candidates"]
        h = [c.value for c in ws[1]]
        for r in ws.iter_rows(min_row=2, values_only=True):
            out[(r[h.index("exchange")], r[h.index("subreddit")])] = r[h.index("keep (Y/N)")]
    return out

def agreement(fa, fb):
    a, b = _read_coding(fa), _read_coding(fb)
    keys = [k for k in a if a[k] in ("Y", "N") and b.get(k) in ("Y", "N")]
    if not keys:
        print(f"No rows coded by both yet (coder A: {sum(v in ('Y','N') for v in a.values())} rows, "
              f"coder B: {sum(v in ('Y','N') for v in b.values())} rows). Fill 'keep (Y/N)' in both files first.")
        return
    po = sum(a[k] == b[k] for k in keys) / len(keys)
    pa, pb = sum(a[k] == "Y" for k in keys) / len(keys), sum(b[k] == "Y" for k in keys) / len(keys)
    pe = pa * pb + (1 - pa) * (1 - pb)
    print(f"coded by both: {len(keys)}  agreement: {po:.3f}  Cohen's kappa: {(po - pe) / (1 - pe):.3f}")
    dis = [k for k in keys if a[k] != b[k]]
    with open("discovery_disagreements.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["exchange", "subreddit", "coder_A", "coder_B", "final"])
        for k in dis: w.writerow([*k, a[k], b[k], ""])
    print(f"{len(dis)} disagreements -> discovery_disagreements.csv (fill 'final' together)")

def comments_check():
    """Data-sufficiency with comments included, for case and negative-arm subreddits (counts only)."""
    rows = [r for r in csv.DictReader(open("candidates_all.csv", encoding="utf-8"))
            if r["role"] in ("case", "negative") and int(float(r["posts_total_archive"] or 0)) >= 50]
    out = []
    for r in rows:
        wp, wc = weekly(r["subreddit"]), weekly(r["subreddit"], "comments")
        both = {t: wp.get(t, 0) + wc.get(t, 0) for t in set(wp) | set(wc)}
        p52, okp, medp = window_stats(wp, r["t0"])
        c52, okc, medc = window_stats(wc, r["t0"])
        b52, okb, medb = window_stats(both, r["t0"])
        out.append(dict(exchange=r["exchange"], role=r["role"], t0=r["t0"], subreddit=r["subreddit"],
                        months_before_t0=r["months_before_t0"],
                        posts_weeks_ge30=okp, posts_median_wk=medp,
                        comments_weeks_ge30=okc, comments_median_wk=medc,
                        both_weeks_ge30=okb, both_median_wk=medb,
                        # agreed rule (Dec 2026): posts + comments >= 30 in every one of the 26 weeks
                        passes_activity_rule="Y" if okb == 26 else "N"))
        print(f"  {r['exchange']:10s} r/{r['subreddit']:22s} posts {okp:2d}/26 (med {medp:4d})  "
              f"comments {okc:2d}/26 (med {medc:5d})  both {okb:2d}/26 (med {medb:5d})  "
              f"{'PASS' if okb == 26 else 'fail'}")
    with open("sufficiency_with_comments.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, out[0].keys()); w.writeheader(); w.writerows(out)
    print("-> sufficiency_with_comments.csv")

def probe():
    print(json.dumps(get("subreddits/search", {"subreddit_prefix": "celsius", "limit": 3,
          "fields": "display_name,subscribers,created_utc,public_description"}), indent=1)[:1500])
    print(json.dumps(get("time_series", {"key": "r/CelsiusNetwork/posts/count", "precision": "week",
          "after": "2022-01-01", "before": "2022-02-15"}), indent=1)[:1500])
    print(json.dumps(get("posts/search", {"subreddit": "CelsiusNetwork", "after": "2022-01-01",
          "sort": "asc", "limit": 2, "fields": "created_utc,title"}), indent=1)[:800])

if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["--probe"]: probe()
    elif a[:1] == ["--sheets"]: sheets()
    elif a[:1] == ["--comments"]: comments_check()
    elif a[:1] == ["--agreement"]: agreement(a[1], a[2])
    else: run(); sheets()
