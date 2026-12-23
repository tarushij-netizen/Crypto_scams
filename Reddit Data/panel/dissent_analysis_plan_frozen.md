# Dissent analysis plan (frozen 18 Dec 2026, before any AI label of the panel sample was read)

Unit: one exchange window (case, control or negative arm) from matched_sets.csv, 26 weeks before t0,
cut into 13 two-week bins (bin 0 = weeks -26 and -25, bin 12 = weeks -2 and -1).

Data: dissent_sample.csv, up to 20 random messages per bin (seed 42) from panel mentions plus the
exchange's own subreddit; own subreddits without text in the torrent are sampled from the panel only.

Label: AI labels (rel, label, conf) under the task in task.md of job dissent8k. A message counts as
dissent if rel = Y and label = WARNING. AFTERMATH is reported separately and not counted as dissent.

Signal per bin: dissent share = WARNING / relevant messages in the bin. Bins with fewer than 5
relevant messages are marked as missing.

Alert rule: a bin raises an alert if its dissent share is at least 2 times the median of the 3
preceding bins and at least 0.10. The first 3 bins cannot raise an alert.

Outcomes:
1. For each case: the first alert bin, and its lead time in weeks before t0.
2. For each control and negative-arm window: number of alert bins (false alarms per window).
3. Difference in mean dissent share between the last 4 bins and the first 4 bins, case minus the
   median of its controls.

Rules fixed here are not changed after the labels are seen. Any later analysis is reported as
exploratory.
