"""1. The NumPy net gives PyTorch's log-probabilities on the reference rows.
2. ViewMemory, fed a replay's views, builds the same planes as the dataset builder.
   verify_belief.py <net.npz> <ref.npz> <dataset.npz> <games> <replay dir> ...
   (the replay dirs in the order the dataset was built from)"""
import glob, gzip, json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import chess
import numpy as np
from fow.obscuro.prior import BeliefNet
from fow.obscuro.style import PLANES, ViewMemory
net = BeliefNet(sys.argv[1]); ref = np.load(sys.argv[2])
def torch_logp(logits):
    z = logits - logits.max(axis=0, keepdims=True); return z - np.log(np.exp(z).sum(axis=0, keepdims=True))
worst = max(np.abs(net.log_probs(ref["planes"][k]) - torch_logp(ref["logits"][k])).max() for k in range(len(ref["rows"])))
began = time.monotonic(); [net.log_probs(ref["planes"][0]) for _ in range(20)]
print(f"1. NumPy against PyTorch on {len(ref['rows'])} rows: largest difference {worst:.2e}; {1000 * (time.monotonic() - began) / 20:.1f} ms per call")
with np.load(sys.argv[3]) as z: raw = {k: z[k] for k in ("view", "after", "before", "seen", "age", "moveno", "counts", "game")}
def from_columns(r):
    out = np.zeros((PLANES, 64), np.float32); sq = np.arange(64)
    for off, k in ((0, "view"), (14, "after"), (28, "before")): out[off + raw[k][r], sq] = 1
    s = raw["seen"][r]; out[42 + s[s > 0] - 1, sq[s > 0]] = 1
    out[48] = np.minimum(raw["age"][r] / 20.0, 1); out[49] = min(raw["moveno"][r] / 60.0, 1)
    out[50:56] = (raw["counts"][r] / np.array([8, 2, 2, 2, 1, 1], np.float32))[:, None]
    return out.reshape(PLANES, 8, 8)
same = max(np.abs(from_columns(int(r)) - ref["planes"][k]).max() for k, r in enumerate(ref["rows"]))
print(f"   columns to planes against PyTorch: largest difference {same:.2e}")
# 2. replay the first games through ViewMemory, both sides, in the builder's order
row = 0; checked = bad = 0; games = int(sys.argv[4])
paths = []
for d in sys.argv[5:]: paths += sorted(glob.glob(os.path.join(d, "*.json.gz")))
seen_ids = set()
# the builder numbers games by position in its sorted list and keeps those with >= 6 frames
for gi, path in enumerate(paths):
    if checked >= games * 60: break
    gid = os.path.basename(path).split(".")[0]
    if gid in seen_ids: continue
    seen_ids.add(gid)
    d = json.load(gzip.open(path, "rt")); fr = d["frames"]
    if len(fr) < 6: continue
    for white in (True, False):
        key = "white" if white else "black"; memory = ViewMemory(white)
        for i in range(len(fr) - 1):
            memory.observe(fr[i][key])
            if ((i + 1) % 2 == 1) != white: continue
            assert raw["game"][row] == gi, (raw["game"][row], gi, row)
            planes = memory.planes()
            diff = np.abs(planes - from_columns(row)).max()
            bad += diff > 1e-6; checked += 1; row += 1
            memory.note_move(chess.Move.from_uci(fr[i + 1]["move"]), fr[i][key])
print(f"2. ViewMemory against the dataset on {checked} rows of {games} games: {bad} differ")
