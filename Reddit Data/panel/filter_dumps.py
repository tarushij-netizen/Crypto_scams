"""
Option B, step 1: pull exchange mentions out of the per-subreddit Reddit dump files.

Reads each <subreddit>_comments.zst / <subreddit>_submissions.zst line by line (the files are far too
big to open whole), keeps only posts and comments whose text names an exchange from exchanges.csv,
and also counts ALL messages per week, which is the denominator for normalising mention volume.

Authors are stored only as salted hashes. Nothing else about users is kept.

Usage (Windows, from Reddit Data\\panel):
    pip install zstandard
    $env:AUTHOR_SALT = "same-long-random-text-every-time"
    python filter_dumps.py "D:\\reddit_dumps"          # folder where qBittorrent saved the files
    python filter_dumps.py "D:\\reddit_dumps" --only btc   # one subreddit (quick test)

Output (in Reddit Data\\panel\\panel_data):
    mentions_<subreddit>_<comments|submissions>.csv.gz   one row per matching message
    weekly_totals_<subreddit>_<comments|submissions>.csv all messages per week (matched or not)
    match_summary.csv                                     messages per exchange per file
"""
import csv, gzip, hashlib, io, json, os, re, sys, time
from datetime import datetime, timedelta, timezone

PANEL = ["CryptoCurrency", "Bitcoin", "btc", "CryptoMarkets", "ethtrader",
         "CryptoCurrencies", "BitcoinMarkets", "CryptoIndia"]
EXCHANGES_CSV = os.path.join("..", "discovery", "exchanges.csv")
OUT = "panel_data"
START, END = "2012-01-01", "2025-01-01"          # covers every case window, Mt. Gox (2014) to Bittrex (2023)
SALT = os.environ.get("AUTHOR_SALT", "change-this-salt")
PROGRESS_EVERY = 2_000_000

T_START = int(datetime.fromisoformat(START).replace(tzinfo=timezone.utc).timestamp())
T_END = int(datetime.fromisoformat(END).replace(tzinfo=timezone.utc).timestamp())
CREATED = re.compile(r'"created_utc"\s*:\s*"?(\d+)')


# ---------- exchange name patterns
def load_patterns():
    terms = {}                                   # term -> exchange
    for r in csv.DictReader(open(EXCHANGES_CSV, encoding="utf-8")):
        names = {r["exchange"].lower()}
        for v in r["variants"].split(";"):
            v = v.strip().lstrip("=").lower()
            if v:
                names |= {v, v.replace("_", " "), v.replace("_", "."), v.replace("_", "")}
        for n in names:
            if len(n) >= 3:
                terms.setdefault(n, r["exchange"])
    alt = "|".join(sorted((re.escape(t) for t in terms), key=len, reverse=True))
    # word boundaries so that "ftx" does not match inside other words
    return re.compile(rf"(?<![a-z0-9])({alt})(?![a-z0-9])"), terms


# ---------- reading .zst line by line
def open_zst(path):
    try:
        import zstandard
        fh = open(path, "rb")
        reader = zstandard.ZstdDecompressor(max_window_size=2 ** 31).stream_reader(fh)
        return io.TextIOWrapper(reader, encoding="utf-8", errors="replace")
    except ImportError:
        from compression import zstd                       # Python 3.14+ standard library
        return zstd.open(path, "rt", encoding="utf-8", errors="replace",
                         options={zstd.DecompressionParameter.window_log_max: 31})


def week_of(ts):
    d = datetime.fromtimestamp(ts, tz=timezone.utc)
    return (d - timedelta(days=d.weekday())).strftime("%Y-%m-%d")


def hash_author(a):
    if not a or a in ("[deleted]", "[removed]"):
        return "[deleted]"
    return hashlib.sha256((SALT + a).encode()).hexdigest()[:16]


FIELDS = ["id", "subreddit", "type", "created_utc", "week", "exchanges", "terms", "author_hash",
          "score", "text", "link_id", "parent_id", "removed", "author_deleted"]


def process(path, sub, kind, pattern, terms, summary):
    out_csv = os.path.join(OUT, f"mentions_{sub}_{kind}.csv.gz")
    out_tot = os.path.join(OUT, f"weekly_totals_{sub}_{kind}.csv")
    if os.path.exists(out_csv) and os.path.exists(out_tot):
        print(f"  {sub} {kind}: already done, skipping")
        return
    tmp = out_csv + ".part"
    totals, matched, n, t0 = {}, {}, 0, time.time()
    with open_zst(path) as f, gzip.open(tmp, "wt", encoding="utf-8", newline="") as g:
        w = csv.DictWriter(g, FIELDS)
        w.writeheader()
        for line in f:
            n += 1
            if n % PROGRESS_EVERY == 0:
                print(f"    {n:,} lines, {sum(matched.values()):,} matches, {time.time() - t0:,.0f}s")
            m = CREATED.search(line)
            if not m:
                continue
            ts = int(m.group(1))
            if ts < T_START or ts >= T_END:
                continue
            wk = week_of(ts)
            totals[wk] = totals.get(wk, 0) + 1
            if not pattern.search(line.lower()):           # cheap check on the raw line first
                continue
            obj = json.loads(line)
            text = (obj.get("title", "") + "\n" + obj.get("selftext", "")) if kind == "submissions" \
                else obj.get("body", "")
            found = set(pattern.findall(text.lower()))     # confirm on the text itself, not on metadata
            if not found:
                continue
            exch = sorted({terms[t] for t in found})
            for e in exch:
                matched[e] = matched.get(e, 0) + 1
            body = obj.get("body", obj.get("selftext", ""))
            w.writerow(dict(
                id=obj.get("id"), subreddit=sub, type=kind[:-1],
                created_utc=datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(), week=wk,
                exchanges=";".join(exch), terms=";".join(sorted(found)),
                author_hash=hash_author(obj.get("author")), score=obj.get("score"), text=text,
                link_id=obj.get("link_id", ""), parent_id=obj.get("parent_id", ""),
                removed=int(body in ("[removed]", "[deleted]") or bool(obj.get("removed_by_category"))),
                author_deleted=int(obj.get("author") in ("[deleted]", None))))
    with open(out_tot, "w", newline="", encoding="utf-8") as h:
        cw = csv.writer(h)
        cw.writerow(["week", "messages"])
        for wk in sorted(totals):
            cw.writerow([wk, totals[wk]])
    os.replace(tmp, out_csv)
    for e, c in matched.items():
        summary.append(dict(subreddit=sub, type=kind, exchange=e, messages=c))
    print(f"  {sub} {kind}: {n:,} lines read, {sum(totals.values()):,} in {START[:4]}-{END[:4]}, "
          f"{sum(matched.values()):,} exchange mentions, {time.time() - t0:,.0f}s")


def find_dumps(root):
    found = {}
    for dirpath, _, files in os.walk(root):
        for fn in files:
            for sub in PANEL:
                for kind in ("comments", "submissions"):
                    if fn.lower() == f"{sub}_{kind}.zst".lower():
                        found[(sub, kind)] = os.path.join(dirpath, fn)
    return found


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    root = sys.argv[1]
    only = sys.argv[sys.argv.index("--only") + 1:] if "--only" in sys.argv else PANEL
    if SALT == "change-this-salt":
        print("Tip: set AUTHOR_SALT first, e.g.  $env:AUTHOR_SALT = 'some-long-random-text'")
    os.makedirs(OUT, exist_ok=True)
    pattern, terms = load_patterns()
    dumps = find_dumps(root)
    missing = [f"{s}_{k}.zst" for s in only for k in ("comments", "submissions") if (s, k) not in dumps]
    if missing:
        print("Not found yet (skipped):", ", ".join(missing))
    summary = []
    for (sub, kind), path in sorted(dumps.items()):
        if sub in only:
            print(f"== r/{sub} {kind}: {path}")
            process(path, sub, kind, pattern, terms, summary)
    if summary:
        p = os.path.join(OUT, "match_summary.csv")
        new = not os.path.exists(p)
        with open(p, "a", newline="", encoding="utf-8") as h:
            cw = csv.DictWriter(h, ["subreddit", "type", "exchange", "messages"])
            if new:
                cw.writeheader()
            cw.writerows(summary)
        print(f"-> {p}")
