# Collection step (Revision Package 4.3-4.4)

Copy `collect_panel.py` into `Reddit Data/discovery/` and run it from there.

1. Both coders fill `coding_A.xlsx` and `coding_B.xlsx`, then `python discover_subreddits.py --agreement coding_A.xlsx coding_B.xlsx` and fill `final` in `discovery_disagreements.csv`.
2. `python collect_panel.py --match` -> `control_candidates.csv` (every case-control pair with the rule it failed) and `matched_sets.csv` (3 picked controls per case, plus the negative arm).
3. `python collect_panel.py --probe` once, then `--collect` (resumable; rerun after any stop).
4. `--panel`, then `--weekly` -> `weekly_signals.csv` (volume, author HHI, new-author share, removals; dissent comes after the lexicon is frozen).
5. `--manifest` -> `release/ids_manifest.csv` for the artefact release.

Add to `.gitignore` before committing:
```
**/raw/
**/salt.txt
```
`t0_check.csv`: failure dates checked against news headlines (pages not opened yet).
