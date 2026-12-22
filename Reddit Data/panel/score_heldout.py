"""
Dissent step 3b: score every message with a model that NEVER saw the exchanges of that matched set.

Why: score_all.py uses final_model, which was trained on labelled posts of all 20 exchanges,
including the ones it then scores. Here, for each matched set (case or negative-arm exchange plus
its controls), RoBERTa is trained only on labelled posts of the OTHER exchanges, and that one model
scores the case and its controls. Case and controls are therefore always judged by the same model.

Same settings as dissent_classifier.ipynb (3 epochs, lr 2e-5, batch 16, max_len 128, class-weighted
loss, names masked as [EXCHANGE]) and same windows, filters and cleaning as score_all.py.
3 seeds x 9 sets = 27 trainings. Finished runs are skipped if the script is started again.

Also scores two sensitivity dates: QuadrigaCX t0 = 2019-01-14, Celsius t0 = 2022-06-13.

Output (counts and sample ids only, no Reddit text; no model is saved):
    classifier_results/heldout/run_<set>_<seed>.csv     weekly counts of one run
    classifier_results/heldout/eval_<set>_<seed>.csv    predictions on the held-out labelled posts
    classifier_results/scored_heldout.csv               all runs together  <- attach this one
    classifier_results/heldout_eval.csv                 all predictions    <- and this one

Usage (Windows, conda env "dissent", from Reddit Data\\panel):
    & "C:\\Users\\User\\anaconda3\\envs\\dissent\\python.exe" score_heldout.py --dumps "D:\\reddit_dumps\\reddit\\subreddits24" --quick
    (test, few minutes; then the same line without --quick)
    python score_heldout.py --dumps "D:\\reddit_dumps\\reddit\\subreddits24"
"""
import os; os.environ["USE_HUB_KERNELS"] = "NO"   # before transformers is imported, as in the notebook
import argparse, csv, glob, gzip, json, random, re, sys, time
from collections import defaultdict
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer, get_linear_schedule_with_warmup

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sample_dissent import DATA, WEEKS, MAXLEN, monday, open_zst

csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))
RES = "classifier_results"
SEEDS = [13, 42, 77]
MAX_LEN, EPOCHS, LR, BATCH, WARMUP, WD = 128, 3, 2e-5, 16, 0.1, 0.01
SENSITIVITY = {"QuadrigaCX": "2019-01-14", "Celsius": "2022-06-13"}
DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
COLS = ["set_id", "variant", "seed", "exchange", "role", "t0", "week", "source", "n_messages", "n_pred_warning", "sum_prob"]


def slug(s):
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")


def set_seed(s):
    random.seed(s); np.random.seed(s); torch.manual_seed(s); torch.cuda.manual_seed_all(s)


def name_pattern(D):
    """Exchange names to mask: built exactly as in dissent_classifier.ipynb."""
    ex = pd.read_csv("../discovery/exchanges.csv"); own = pd.read_csv("own_subreddits.csv")
    names = set(ex.exchange) | set(own.exchange) | set(own.subreddit) | set(D.exchange)
    for v in ex.variants.dropna():
        names |= {x.strip().lstrip("=") for x in v.split(";") if x.strip()}
    names = sorted({n for n in names if len(n) >= 3}, key=len, reverse=True)
    return re.compile(r"(?<![a-z0-9])(" + "|".join(re.escape(n.lower()).replace("_", "[_ .]?") for n in names)
                      + r")(?![a-z0-9])", re.I)


def load_labels():
    S = pd.read_csv(os.path.join(DATA, "dissent_sample.csv")); L = pd.read_csv(os.path.join(DATA, "dissent_labels.csv"))
    D = S[["sample_id", "text"]].merge(L, on="sample_id")
    D = D[D.status == "read"].drop_duplicates("key").reset_index(drop=True)
    D["y"] = (D.rel.eq("Y") & D.label.eq("WARNING")).astype(int)
    rx = name_pattern(D)
    D["text_masked"] = D.text.astype(str).map(lambda t: rx.sub("[EXCHANGE]", t))
    return D, rx


def load_windows():
    """One entry per set, date variant and exchange."""
    W, seen = [], set()
    for s in csv.DictReader(open(os.path.join(DATA, "matched_sets.csv"), encoding="utf-8")):
        members = [(s["case"], s["role"])]
        if not s["control"].startswith("ONLY"):
            members.append((s["control"], "control"))
        dates = [("main", s["t0"])]
        if s["set_id"] in SENSITIVITY:
            dates.append(("sensitivity", SENSITIVITY[s["set_id"]]))
        for ex, role in members:
            for variant, t0 in dates:
                if (s["set_id"], variant, ex) not in seen:
                    seen.add((s["set_id"], variant, ex))
                    W.append(dict(set_id=s["set_id"], variant=variant, exchange=ex, role=role, t0=t0,
                                  start=monday(datetime.fromisoformat(t0).replace(tzinfo=timezone.utc))))
    return W


def load_messages(W, rx, dumps, limit):
    """Reads all messages once. Returns masked texts and, per set, (message, window, week, source)."""
    by_ex = defaultdict(list)
    for i, w in enumerate(W):
        by_ex[w["exchange"]].append(i)
    texts, hits = [], defaultdict(list)

    def offer(ex, ts, text, src):
        found = []
        for i in by_ex.get(ex, ()):
            k = (ts - W[i]["start"]).days // 7
            if -WEEKS <= k <= -1:
                found.append((i, k + WEEKS))
        if not found:
            return
        m = len(texts); texts.append(rx.sub("[EXCHANGE]", text[:MAXLEN]))
        for i, week in found:
            hits[W[i]["set_id"]].append((m, i, week, src))

    for f in sorted(glob.glob(os.path.join(DATA, "mentions_*.csv.gz"))):
        n0 = len(texts)
        with gzip.open(f, "rt", encoding="utf-8", newline="") as g:
            for row in csv.DictReader(g):
                if row.get("removed") == "1" or not row["text"].strip():
                    continue
                ts = datetime.fromisoformat(row["created_utc"])
                for ex in row["exchanges"].split(";"):
                    offer(ex, ts, row["text"], "panel")
                if limit and len(texts) - n0 >= limit:
                    break
        print(f"  {os.path.basename(f)}: {len(texts) - n0:,}", flush=True)

    textless = []
    for r in csv.DictReader(open("own_subreddits.csv", encoding="utf-8")):
        ex, sub = r["exchange"], r["subreddit"]
        if ex not in by_ex:
            continue
        for kind in ("submissions", "comments"):
            path = os.path.join(dumps, f"{sub}_{kind}.zst")
            if not os.path.exists(path):
                textless.append(f"{sub}_{kind}"); continue
            n0 = len(texts)
            for line in open_zst(path):
                try:
                    o = json.loads(line); ts = datetime.fromtimestamp(int(float(o["created_utc"])), tz=timezone.utc)
                except (ValueError, KeyError, TypeError):
                    continue
                text = ((o.get("title") or "") + "\n" + (o.get("selftext") or "")) if kind == "submissions" else (o.get("body") or "")
                if text.strip() in ("", "[removed]", "[deleted]") or o.get("removed_by_category"):
                    continue
                offer(ex, ts, text, "own")
                if limit and len(texts) - n0 >= limit:
                    break
            print(f"  {os.path.basename(path)}: {len(texts) - n0:,}", flush=True)
    if textless:
        print("  No text for (panel only):", ", ".join(textless))
    return texts, hits


def train(name, tok, texts, y, seed, epochs):
    set_seed(seed)
    enc = tok(texts, truncation=True, max_length=MAX_LEN, padding="max_length", return_tensors="pt")
    ids, att, lab = enc["input_ids"], enc["attention_mask"], torch.tensor(y).long()   # Windows can give int32
    model = AutoModelForSequenceClassification.from_pretrained(name, num_labels=2).to(DEVICE)
    w = torch.tensor([1.0, (y == 0).sum() / max((y == 1).sum(), 1)], dtype=torch.float).to(DEVICE)
    loss_fn = torch.nn.CrossEntropyLoss(weight=w)
    opt = torch.optim.AdamW(model.parameters(), lr=LR, weight_decay=WD)
    steps = epochs * int(np.ceil(len(y) / BATCH))
    sch = get_linear_schedule_with_warmup(opt, int(WARMUP * steps), steps)
    scaler = torch.amp.GradScaler(enabled=DEVICE == "cuda")
    model.train()
    for ep in range(epochs):
        order = np.random.RandomState(seed + ep).permutation(len(y))
        for i in range(0, len(order), BATCH):
            b = torch.as_tensor(order[i:i + BATCH])
            with torch.autocast(device_type=DEVICE, enabled=DEVICE == "cuda"):
                out = model(input_ids=ids[b].to(DEVICE), attention_mask=att[b].to(DEVICE)).logits
            loss = loss_fn(out.float(), lab[b].to(DEVICE))
            opt.zero_grad(); scaler.scale(loss).backward(); scaler.step(opt); scaler.update(); sch.step()
    return model.eval()


@torch.inference_mode()
def predict(model, tok, texts, batch):
    order = np.argsort([len(t) for t in texts], kind="stable"); p = np.zeros(len(texts))
    for i in range(0, len(order), batch):
        b = order[i:i + batch]
        enc = tok([texts[j] for j in b], truncation=True, max_length=MAX_LEN, padding=True, return_tensors="pt").to(DEVICE)
        with torch.autocast(device_type=DEVICE, enabled=DEVICE == "cuda"):
            out = model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"]).logits
        p[b] = torch.softmax(out.float(), -1)[:, 1].cpu().numpy()
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dumps", required=True)
    ap.add_argument("--batch", type=int, default=256, help="scoring batch size")
    ap.add_argument("--model", default="roberta-base")
    ap.add_argument("--cpu", action="store_true", help="allow running without a GPU (very slow)")
    ap.add_argument("--quick", action="store_true", help="test: 1 seed, 1 epoch, 300 training posts, 200 messages per file")
    a = ap.parse_args()
    tag = "heldout_quick" if a.quick else "heldout"
    out = os.path.join(RES, tag); os.makedirs(out, exist_ok=True)
    seeds, epochs = (SEEDS[:1], 1) if a.quick else (SEEDS, EPOCHS)
    print("python:", sys.executable, "\ndevice:", DEVICE, flush=True)
    if DEVICE == "cpu" and not a.cpu:
        sys.exit("STOPPED: no GPU found. This is probably the wrong Python: the path above should contain envs\\dissent.\n"
                 "Start the script with the full path of the dissent env's python.exe.")

    D, rx = load_labels()
    print(f"labels: {len(D):,} posts, {D.exchange.nunique()} exchanges, WARNING {D.y.sum():,}")
    W = load_windows(); sets = list(dict.fromkeys(w["set_id"] for w in W))
    print("reading messages", flush=True)
    texts, hits = load_messages(W, rx, a.dumps, 200 if a.quick else 0)
    print(f"{len(texts):,} messages in the windows of {len(sets)} sets", flush=True)
    tok = AutoTokenizer.from_pretrained(a.model)

    total, n = len(sets) * len(seeds), 0
    for sid in sets:
        members = {w["exchange"] for w in W if w["set_id"] == sid}
        te = D.exchange.isin(members)
        # a post that also names a member, or has the same text as a held-out post, is not trained on
        tr = ~te & ~D.post_id.isin(D.post_id[te]) & ~D.text_masked.isin(D.text_masked[te])
        assert not set(D.exchange[tr]) & members
        for seed in seeds:
            n += 1
            f_run = os.path.join(out, f"run_{slug(sid)}_{seed}.csv"); f_ev = os.path.join(out, f"eval_{slug(sid)}_{seed}.csv")
            if os.path.exists(f_run):
                print(f"[{n}/{total}] {sid} seed {seed}: done before, skipped"); continue
            t = time.time(); T = D[tr]
            if a.quick:
                T = T.sample(min(300, len(T)), random_state=seed)
            model = train(a.model, tok, list(T.text_masked), T.y.values, seed, epochs)
            E = D.loc[te, ["sample_id", "exchange", "y"]].copy()
            E["p"] = predict(model, tok, list(D.text_masked[te]), a.batch).round(4)
            E.insert(0, "seed", seed); E.insert(0, "set_id", sid); E.to_csv(f_ev, index=False)

            H = hits[sid]; msgs = sorted({h[0] for h in H})
            prob = dict(zip(msgs, predict(model, tok, [texts[m] for m in msgs], a.batch))) if msgs else {}
            agg = defaultdict(lambda: [0, 0, 0.0])
            for m, i, week, src in H:
                c = agg[(i, week, src)]; c[0] += 1; c[1] += int(prob[m] >= 0.5); c[2] += float(prob[m])
            rows = [[sid, w["variant"], seed, w["exchange"], w["role"], w["t0"], week, src,
                     *agg[(i, week, src)][:2], round(agg[(i, week, src)][2], 3)]
                    for i, w in enumerate(W) if w["set_id"] == sid for week in range(WEEKS) for src in ("panel", "own")]
            pd.DataFrame(rows, columns=COLS).to_csv(f_run + ".tmp", index=False); os.replace(f_run + ".tmp", f_run)
            del model
            if DEVICE == "cuda":
                torch.cuda.empty_cache()
            print(f"[{n}/{total}] {sid} seed {seed}: trained on {len(T):,} posts without {', '.join(sorted(members))}; "
                  f"{len(msgs):,} messages scored; {(time.time() - t) / 60:.1f} min", flush=True)

    f1 = os.path.join(RES, f"scored_{tag}.csv"); f2 = os.path.join(RES, f"{tag}_eval.csv")
    pd.concat([pd.read_csv(f) for f in sorted(glob.glob(os.path.join(out, "run_*.csv")))]).to_csv(f1, index=False)
    pd.concat([pd.read_csv(f) for f in sorted(glob.glob(os.path.join(out, "eval_*.csv")))]).to_csv(f2, index=False)
    print(f"\nDone -> {f1}\n        {f2}\nNo Reddit text in either file. Attach both to the chat.")


if __name__ == "__main__":
    main()
