"""
Dissent step 3: score EVERY message in every window with the final classifier.

For each case, control and negative-arm window in panel_data/matched_sets.csv (26 full weeks
before t0, 13 two-week bins), reads all messages about that exchange, from the panel mentions
(mentions_*.csv.gz) and its own subreddit (.zst dumps). It uses exactly the same windows,
filters and text cleaning as sample_dissent.py. Each message is masked the same way as in
training and scored by classifier_results/final_model.

Output: counts only, no text and no post ids, so this file is safe to share and push:
    classifier_results/scored_bins.csv
        exchange, t0, role, set_id, bin, n_messages, n_panel, n_own,
        n_pred_warning (prob >= 0.5), sum_prob (expected WARNING count)

Usage (Windows, conda env "dissent", from Reddit Data\\panel):
    python score_all.py --dumps "D:\\reddit_dumps\\reddit\\subreddits24"
Optional: --batch 256   --limit 2000 (quick test: stop after this many messages)
"""
import argparse, csv, glob, gzip, json, os, re, sys, time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import numpy as np
import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # sample_dissent.py sits beside this file
from sample_dissent import DATA, WEEKS, BIN_WEEKS, NBINS, MAXLEN, monday, open_zst

csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))
MODEL_DIR = os.path.join("classifier_results", "final_model")
OUT = os.path.join("classifier_results", "scored_bins.csv")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dumps", required=True, help="folder with the own-subreddit .zst files")
    ap.add_argument("--batch", type=int, default=256)
    ap.add_argument("--limit", type=int, default=0, help="stop after this many messages (test run)")
    args = ap.parse_args()

    # ---- model -----------------------------------------------------------------------------
    cfg = json.load(open(os.path.join(MODEL_DIR, "dissent_config.json"), encoding="utf-8"))
    name_re = re.compile(cfg["mask_regex"], re.I)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    tok = AutoTokenizer.from_pretrained(MODEL_DIR)
    model = AutoModelForSequenceClassification.from_pretrained(MODEL_DIR).to(device).eval()
    print(f"model: {cfg['model']} ({cfg['hf_name']}), max_len {cfg['max_len']}, device {device}", flush=True)
    if device == "cpu":
        print("WARNING: no GPU found - this will be very slow. Check that the 'dissent' env is active.")

    # ---- windows (same as sample_dissent.py) ---------------------------------------------
    sets = list(csv.DictReader(open(os.path.join(DATA, "matched_sets.csv"), encoding="utf-8")))
    windows = {}
    for s in sets:
        windows.setdefault(s["case"], set()).add((s["t0"], s["role"], s["set_id"]))
        if not s["control"].startswith("ONLY"):
            windows.setdefault(s["control"], set()).add((s["t0"], "control", s["set_id"]))
    starts = {(ex, t0): monday(datetime.fromisoformat(t0).replace(tzinfo=timezone.utc))
              for ex, ws in windows.items() for t0, _, _ in ws}

    def bin_of(ex, ts):
        out = []
        for t0, _, _ in windows.get(ex, ()):
            k = (ts - starts[(ex, t0)]).days // 7
            if -WEEKS <= k <= -1:
                out.append((t0, (k + WEEKS) // BIN_WEEKS))
        return out

    # ---- scoring in batches ------------------------------------------------------------------
    agg = defaultdict(lambda: dict(n=0, n_panel=0, n_own=0, n_pred=0, sum_prob=0.0))
    buf_text, buf_keys = [], []
    done = [0]
    t_start = time.time()

    @torch.inference_mode()
    def flush():
        if not buf_text:
            return
        enc = tok(buf_text, truncation=True, max_length=cfg["max_len"], padding=True, return_tensors="pt").to(device)
        with torch.autocast(device_type=device, enabled=device == "cuda"):
            p = torch.softmax(model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"]).logits.float(), -1)[:, 1]
        for prob, (keys, src) in zip(p.cpu().numpy(), buf_keys):
            for k in keys:
                a = agg[k]
                a["n"] += 1; a["n_" + src] += 1
                a["n_pred"] += int(prob >= 0.5); a["sum_prob"] += float(prob)
        done[0] += len(buf_text)
        buf_text.clear(); buf_keys.clear()
        if done[0] % (args.batch * 40) < args.batch:
            rate = done[0] / (time.time() - t_start)
            print(f"  {done[0]:,} messages scored ({rate:,.0f}/s)", flush=True)

    def offer(ex, ts, text, src):
        hits = bin_of(ex, ts)
        if not hits:
            return False
        buf_text.append(name_re.sub("[EXCHANGE]", text[:MAXLEN]))
        buf_keys.append(([(ex, t0, b) for t0, b in hits], src))
        if len(buf_text) >= args.batch:
            flush()
        return bool(args.limit) and done[0] >= args.limit

    stop = False
    # 1. panel mentions (one row can name several exchanges)
    for f in sorted(glob.glob(os.path.join(DATA, "mentions_*.csv.gz"))):
        if stop: break
        print("reading", os.path.basename(f), flush=True)
        with gzip.open(f, "rt", encoding="utf-8", newline="") as g:
            for row in csv.DictReader(g):
                if row.get("removed") == "1" or not row["text"].strip():
                    continue
                ts = datetime.fromisoformat(row["created_utc"])
                for ex in row["exchanges"].split(";"):
                    if offer(ex, ts, row["text"], "panel"):
                        stop = True
                if stop: break

    # 2. own subreddits
    textless = []
    for r in csv.DictReader(open("own_subreddits.csv", encoding="utf-8")):
        if stop: break
        ex, sub = r["exchange"], r["subreddit"]
        if ex not in windows:
            continue
        for kind in ("submissions", "comments"):
            if stop: break
            path = os.path.join(args.dumps, f"{sub}_{kind}.zst")
            if not os.path.exists(path):
                textless.append(f"{sub}_{kind}"); continue
            print("reading", os.path.basename(path), flush=True)
            for line in open_zst(path):
                try:
                    o = json.loads(line); ts = datetime.fromtimestamp(int(float(o["created_utc"])), tz=timezone.utc)
                except (ValueError, KeyError, TypeError):
                    continue
                text = (o.get("title", "") + "\n" + o.get("selftext", "")) if kind == "submissions" else o.get("body", "")
                if text.strip() in ("", "[removed]", "[deleted]") or o.get("removed_by_category"):
                    continue
                if offer(ex, ts, text, "own"):
                    stop = True; break
    flush()

    # ---- write counts ----------------------------------------------------------------------
    roles = {(ex, t0): (role, sid) for ex, ws in windows.items() for t0, role, sid in ws}
    os.makedirs("classifier_results", exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as h:
        w = csv.writer(h)
        w.writerow(["exchange", "t0", "role", "set_id", "bin", "n_messages", "n_panel", "n_own", "n_pred_warning", "sum_prob"])
        for (ex, t0) in sorted(roles):
            role, sid = roles[(ex, t0)]
            for b in range(NBINS):
                a = agg.get((ex, t0, b), dict(n=0, n_panel=0, n_own=0, n_pred=0, sum_prob=0.0))
                w.writerow([ex, t0, role, sid, b, a["n"], a["n_panel"], a["n_own"], a["n_pred"], round(a["sum_prob"], 2)])
    if textless:
        print("\nNo text for these own subreddits (panel only):", ", ".join(textless))
    mins = (time.time() - t_start) / 60
    print(f"\n{done[0]:,} messages scored in {mins:.1f} min -> {OUT}")
    print("This file holds counts only. Attach scored_bins.csv to the chat.")


if __name__ == "__main__":
    main()
