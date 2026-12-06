"""Draw a stratified annotation sample: scam x period (pre/post collapse) x keyword-hit."""
import pandas as pd, numpy as np, re, sys
D = sys.argv[1]; OUT = sys.argv[2]
SEED = 42
FILES = {"FTX":"reddit_sentiment_data_FTX_2024.csv","Celsius":"reddit_sentiment_data_Celsius_2024.csv",
         "OneCoin":"reddit_sentiment_data_Onecoin_2024.csv","Centra":"reddit_sentiment_data_Centra_2024.csv"}
COLLAPSE = {"FTX":"2022-11-08","Celsius":"2022-06-12","Centra":"2018-04-01","OneCoin":"2019-03-06"}
KW = ["withdraw","frozen","suspended","bankrupt","insolvent","rug pull","exit scam","fraud","scam","ponzi",
      "disappeared","missing funds","beware","warning","avoid","stay away","red flag","too good","lost money",
      "phishing","fake","guaranteed","passive income","double","risk-free","limited time","investment opportunity"]
PER_CELL = 125          # per scam x period  -> 250 per scam, 1000 total
DOUBLE_PER_SCAM = 75    # second-annotator subset -> 300 total

frames = []
for scam, f in FILES.items():
    df = pd.read_csv(f"{D}/{f}", usecols=["id","type","timestamp_utc","text"])
    df["scam"] = scam
    frames.append(df)
df = pd.concat(frames, ignore_index=True)
df["ts"] = pd.to_datetime(df.timestamp_utc, errors="coerce")
df["text"] = df.text.astype(str).str.strip()
df = df[~df.text.str.fullmatch(r"\[(deleted|removed)\]|nan", case=False)]
df = df[df.text.str.split().str.len() >= 5]
df = df.dropna(subset=["ts"]).drop_duplicates(subset=["text"])
df["period"] = np.where(df.ts < df.scam.map(COLLAPSE).map(pd.Timestamp), "pre", "post")
low = df.text.str.lower()
df["kw_hit"] = low.apply(lambda t: int(any(k in t for k in KW)))

rng = np.random.default_rng(SEED); picks = []
pop = df.groupby(["scam","period","kw_hit"]).size().rename("population")
for (scam, period), g in df.groupby(["scam","period"]):
    want = {1: PER_CELL // 2 + PER_CELL % 2, 0: PER_CELL // 2}
    for h in (1, 0):
        sub = g[g.kw_hit == h]
        n = min(len(sub), want[h])
        want[1 - h] += want[h] - n if h == 1 else 0   # top up from the other stratum if short
        picks.append(sub.sample(n=n, random_state=SEED))
s = pd.concat(picks)
# if a cell is still short (e.g., Centra pre), it simply has fewer rows; report it
s = s.merge(pop.reset_index(), on=["scam","period","kw_hit"])
s["sample_n"] = s.groupby(["scam","period","kw_hit"]).id.transform("count")
s["weight"] = s.population / s.sample_n                       # inverse inclusion probability
s = s.sample(frac=1, random_state=SEED).reset_index(drop=True)  # blind order
s.insert(0, "item_no", range(1, len(s) + 1))
s["double"] = 0
for scam, g in s.groupby("scam"):
    s.loc[g.sample(n=min(DOUBLE_PER_SCAM, len(g)), random_state=SEED).index, "double"] = 1
s[["item_no","id","scam","type","ts","period","kw_hit","population","sample_n","weight","double"]] \
    .to_csv(f"{OUT}/sample_key.csv", index=False)
s.to_pickle(f"{OUT}/sample.pkl")
print("population:\n", pop.unstack().to_string())
print("\nsampled:\n", s.groupby(["scam","period","kw_hit"]).size().unstack().to_string())
print("\ntotal", len(s), "| double-labelled", s.double.sum())
