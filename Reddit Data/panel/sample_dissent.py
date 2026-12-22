"""
Dissent step 1: draw a random sample of messages for AI labelling.

For every case, control and negative-arm exchange in panel_data/matched_sets.csv, takes the 26 full
weeks before its t0, cuts them into 13 two-week bins, and draws up to 20 messages per bin at random
from all messages about that exchange: panel mentions (mentions_*.csv.gz) plus every message in its
own subreddit (the .zst dumps). Own subreddits that are not in the torrent (counted from the API)
have no text here, so those exchanges are sampled from the panel only; the output says which.

The sample is fixed by a seed, so running this again gives the same rows.
No usernames are written. The output holds Reddit text: do NOT push it to GitHub.

Usage (Windows, from Reddit Data\\panel):
    python sample_dissent.py --dumps "D:\\reddit_dumps\\reddit\\subreddits24"
Output: panel_data\\dissent_sample.csv  and  panel_data\\dissent_pool_sizes.csv
"""
import argparse, csv, glob, gzip, io, json, os, random, sys
from datetime import datetime, timedelta, timezone

csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))
DATA = "panel_data"
WEEKS, BIN_WEEKS, PER_BIN, SEED, MAXLEN = 26, 2, 20, 42, 2000
NBINS = WEEKS // BIN_WEEKS


def monday(d):
    return (d - timedelta(days=d.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


def open_zst(path):
    try:
        import zstandard
        r = zstandard.ZstdDecompressor(max_window_size=2 ** 31).stream_reader(open(path, "rb"))
        return io.TextIOWrapper(r, encoding="utf-8", errors="replace")
    except ImportError:
        from compression import zstd
        return zstd.open(path, "rt", encoding="utf-8", errors="replace",
                         options={zstd.DecompressionParameter.window_log_max: 31})


class Reservoir:
    """Keeps a uniform random sample of PER_BIN items per (exchange, t0, bin), and counts the pool."""
    def __init__(self):
        self.keep, self.seen, self.rng = {}, {}, {}

    def offer(self, key, item):
        if key not in self.rng:
            self.rng[key] = random.Random(f"{SEED}|{key[0]}|{key[1]}|{key[2]}")
            self.keep[key], self.seen[key] = [], 0
        self.seen[key] += 1
        k, r = self.keep[key], self.rng[key]
        if len(k) < PER_BIN:
            k.append(item)
        else:
            j = r.randrange(self.seen[key])
            if j < PER_BIN:
                k[j] = item


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dumps", required=True, help="folder with the own-subreddit .zst files")
    args = ap.parse_args()

    sets = list(csv.DictReader(open(os.path.join(DATA, "matched_sets.csv"), encoding="utf-8")))
    windows = {}                                   # exchange -> list of (t0, role, set_id)
    for s in sets:
        windows.setdefault(s["case"], set()).add((s["t0"], s["role"], s["set_id"]))
        if not s["control"].startswith("ONLY"):
            windows.setdefault(s["control"], set()).add((s["t0"], "control", s["set_id"]))
    starts = {}
    for ex, ws in windows.items():
        for t0, _, _ in ws:
            m0 = monday(datetime.fromisoformat(t0).replace(tzinfo=timezone.utc))
            starts[(ex, t0)] = m0

    def bin_of(ex, ts):
        out = []
        for t0, _, _ in windows.get(ex, ()):
            k = (ts - starts[(ex, t0)]).days // 7          # week index, -1 = the week before t0
            if -WEEKS <= k <= -1:
                out.append((t0, (k + WEEKS) // BIN_WEEKS))
        return out

    res = Reservoir()
    textless = []

    # 1. panel mentions
    for f in sorted(glob.glob(os.path.join(DATA, "mentions_*.csv.gz"))):
        print("reading", os.path.basename(f), flush=True)
        with gzip.open(f, "rt", encoding="utf-8", newline="") as g:
            for row in csv.DictReader(g):
                if row.get("removed") == "1" or not row["text"].strip():
                    continue
                ts = datetime.fromisoformat(row["created_utc"])
                for ex in row["exchanges"].split(";"):
                    for t0, b in bin_of(ex, ts):
                        res.offer((ex, t0, b), ("panel:" + row["subreddit"], row["id"], row["type"], row["text"]))

    # 2. own subreddits
    own = list(csv.DictReader(open("own_subreddits.csv", encoding="utf-8")))
    for r in own:
        ex, sub = r["exchange"], r["subreddit"]
        if ex not in windows:
            continue
        for kind in ("submissions", "comments"):
            path = os.path.join(args.dumps, f"{sub}_{kind}.zst")
            if not os.path.exists(path):
                textless.append(f"{sub}_{kind}"); continue
            print("reading", os.path.basename(path), flush=True)
            for line in open_zst(path):
                try:
                    o = json.loads(line); ts = datetime.fromtimestamp(int(float(o["created_utc"])), tz=timezone.utc)
                except (ValueError, KeyError, TypeError):
                    continue
                hits = bin_of(ex, ts)
                if not hits:
                    continue
                text = (o.get("title", "") + "\n" + o.get("selftext", "")) if kind == "submissions" else o.get("body", "")
                if text.strip() in ("", "[removed]", "[deleted]") or o.get("removed_by_category"):
                    continue
                for t0, b in hits:
                    res.offer((ex, t0, b), ("own:" + sub, o.get("id"), kind[:-1], text))

    # 3. write
    roles = {(ex, t0): (role, sid) for ex, ws in windows.items() for t0, role, sid in ws}
    n = 0
    with open(os.path.join(DATA, "dissent_sample.csv"), "w", newline="", encoding="utf-8") as h:
        w = csv.writer(h)
        w.writerow(["sample_id", "exchange", "t0", "role", "set_id", "bin", "source", "post_id", "type", "text"])
        for key in sorted(res.keep):
            ex, t0, b = key
            role, sid = roles[(ex, t0)]
            for src, pid, typ, text in res.keep[key]:
                n += 1
                w.writerow([f"s{n:05d}", ex, t0, role, sid, b, src, pid, typ, text[:MAXLEN]])
    with open(os.path.join(DATA, "dissent_pool_sizes.csv"), "w", newline="", encoding="utf-8") as h:
        w = csv.writer(h); w.writerow(["exchange", "t0", "bin", "pool_messages", "sampled"])
        for (ex, t0) in sorted(roles):
            for b in range(NBINS):
                k = (ex, t0, b)
                w.writerow([ex, t0, b, res.seen.get(k, 0), len(res.keep.get(k, []))])
    if textless:
        print("\nNo text for these own subreddits (sampled from the panel only):", ", ".join(textless))
    print(f"\n{n:,} messages -> {DATA}\\dissent_sample.csv")
    print(f"pool sizes -> {DATA}\\dissent_pool_sizes.csv")
    print("Attach dissent_sample.csv and dissent_pool_sizes.csv to the chat. Do not push them to GitHub.")


if __name__ == "__main__":
    main()
