# Run in a notebook cell after both annotators finish.
import pandas as pd
from sklearn.metrics import cohen_kappa_score

A = pd.read_excel("annotation_A_all1000.xlsx", sheet_name="Label")
B = pd.read_excel("annotation_B_300.xlsx", sheet_name="Label")
cols = {"Relevant (Y/N)": "rel", "Label": "lab", "Confidence (1-3)": "conf"}
A = A.rename(columns=cols); B = B.rename(columns=cols)
m = A.merge(B[["Item", "rel", "lab", "conf"]], on="Item", suffixes=("_A", "_B")).dropna(subset=["lab_A", "lab_B"])
print(f"Double-labelled items compared: {len(m)}")

def kappa(a, b, name):
    print(f"{name:32s} kappa = {cohen_kappa_score(a, b):.3f}   raw agreement = {(a == b).mean():.3f}")

kappa(m.rel_A, m.rel_B, "Relevant (Y/N)")
kappa(m.lab_A, m.lab_B, "Label, 4 classes")
kappa(m.lab_A == "WARNING", m.lab_B == "WARNING", "WARNING vs rest")
kappa(m.lab_A.isin(["WARNING", "AFTERMATH"]), m.lab_B.isin(["WARNING", "AFTERMATH"]), "Scam-related vs rest")
display(pd.crosstab(m.lab_A, m.lab_B, rownames=["A"], colnames=["B"]))

# Disagreements -> adjudication sheet (both annotators discuss, write the final label)
dis = m[(m.lab_A != m.lab_B) | (m.rel_A != m.rel_B)][["Item", "Post ID", "Project", "Text", "rel_A", "rel_B", "lab_A", "lab_B"]]
dis["final_rel"] = ""; dis["final_lab"] = ""
dis.to_excel("adjudication.xlsx", index=False)
print(f"{len(dis)} disagreements written to adjudication.xlsx")

# After adjudication: build the gold label file
# adj = pd.read_excel("adjudication.xlsx").set_index("Item")
# gold = A.set_index("Item")[["Post ID", "Project", "rel", "lab"]].copy()
# gold.loc[adj.index, "rel"] = adj.final_rel; gold.loc[adj.index, "lab"] = adj.final_lab
# key = pd.read_csv("sample_key.csv").set_index("item_no")     # period, stratum, sampling weight
# gold.join(key[["period", "kw_hit", "weight", "double"]]).to_csv("gold_labels.csv")
