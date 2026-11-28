"""Print eval_prior.py's results as a table, one row per weighting: read_eval.py <eval.json>"""
import json, sys, numpy as np
R = json.load(open(sys.argv[1])); print(len(R), "decisions,", sum(r["in_set"] for r in R), "with the true position in the set")
names = list(R[0]["schemes"])
print(f"{'scheme':16s} {'mean P(true)':>12s} {'median':>8s} {'log-score':>10s} {'P<0.2|att':>9s} {'ess/n':>7s} | king attacked: {'pred':>6s} {'actual':>6s} | {'pred|att':>8s} {'pred|not':>8s}")
for s in names:
    pt = np.array([r["schemes"][s]["p_true"] for r in R]); pa = np.array([r["schemes"][s]["p_att"] for r in R]); ra = np.array([r["really_attacked"] for r in R])
    ins = np.array([r["in_set"] for r in R])
    logscore = np.mean(np.log(np.maximum(pt[ins], 1e-6)))
    tail = np.mean(pa[ra] < 0.2) if ra.any() else 0.0  # really attacked but the weighting puts < 1/5 on attacked states
    essn = np.median([r["schemes"][s].get("ess", float("nan")) / r["n"] for r in R if r["n"] >= 100] or [float("nan")])
    print(f"{s:16s} {pt.mean():12.4f} {np.median(pt):8.4f} {logscore:10.3f} {tail:9.3f} {essn:7.3f} | {pa.mean():6.3f} {ra.mean():6.3f} | {pa[ra].mean() if ra.any() else 0:8.3f} {pa[~ra].mean():8.3f}")
