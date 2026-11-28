"""Training rows for the belief net: what a side saw when it was to move, and where the
opponent's pieces really were. Both sides of every replay are used (each is an observer
of the other). Encoding and memory planes are exactly those of fow/obscuro/style.py
(ViewMemory), so the bot can show the net the same input.

    python build_belief_dataset.py <out.npz> <replay dir> [<replay dir> ...]
"""
import glob, gzip, json, os, sys
import numpy as np
ORDER = "PNBRQK"
def encode(view, white):
    codes = np.empty(64, np.uint8)
    for s, c in enumerate(view):
        t = s if white else s ^ 56
        if c == "-": codes[t] = 0
        elif c == "?": codes[t] = 13
        else: codes[t] = 1 + ORDER.index(c.upper()) + (0 if c.isupper() == white else 6)
    return codes
cols = {k: [] for k in ("view", "after", "before", "seen", "age", "truth", "counts", "moveno", "game", "observer", "hidden_team")}
teams = {}
def team_id(name):
    return teams.setdefault(name, len(teams))
paths = []
for d in sys.argv[2:]: paths += sorted(glob.glob(os.path.join(d, "*.json.gz")))
kept = 0; seen_ids = set()
for gi, path in enumerate(paths):
    gid = os.path.basename(path).split(".")[0]
    if gid in seen_ids: continue
    seen_ids.add(gid)
    with gzip.open(path, "rt") as f: d = json.load(f)
    fr = d["frames"]
    if len(fr) < 6: continue
    kept += 1
    for white in (True, False):
        key = "white" if white else "black"
        views = [encode(f[key], white) for f in fr]
        seen = np.zeros(64, np.uint8); age = np.zeros(64, np.uint8); blank = np.full(64, 13, np.uint8)
        counts = np.array([8, 2, 2, 2, 1, 1], np.int32)
        obs_id = team_id(d["white"] if white else d["black"]); hid_id = team_id(d["black"] if white else d["white"])
        for i in range(len(fr) - 1):  # frame i: the position before move i + 1
            v = views[i]
            enemy = (v >= 7) & (v <= 12)
            seen[enemy] = v[enemy] - 6; age[enemy] = 0
            seen[v <= 6] = 0
            hidden = v == 13
            w = hidden & (seen > 0)
            age[w] = np.minimum(age[w].astype(np.int32) + 1, 255)
            our_move = ((i + 1) % 2 == 1) == white
            if our_move:
                truth = encode(fr[i]["board"], white)
                cols["view"].append(v); cols["after"].append(views[i - 1] if i >= 1 else blank); cols["before"].append(views[i - 2] if i >= 2 else blank)
                cols["seen"].append(np.where(hidden, seen, 0).astype(np.uint8)); cols["age"].append(np.where(hidden, age, 0).astype(np.uint8))
                cols["truth"].append(np.where((truth >= 7) & (truth <= 12), truth - 6, 0).astype(np.uint8))
                cols["counts"].append(np.clip(counts, 0, 255).astype(np.uint8))
                cols["moveno"].append(min((i + 2) // 2, 255)); cols["game"].append(gi); cols["observer"].append(obs_id); cols["hidden_team"].append(hid_id)
                # our move: what it captures is known from our view (ViewMemory.note_move)
                mv = fr[i + 1]["move"]; frm = (ord(mv[0]) - 97) + 8 * (int(mv[1]) - 1); to = (ord(mv[2]) - 97) + 8 * (int(mv[3]) - 1)
                target = fr[i][key][to]
                if target not in "-?": counts[ORDER.index(target.upper())] -= 1
                elif fr[i][key][frm] in "Pp" and mv[0] != mv[2]: counts[0] -= 1
    if kept % 1000 == 0: print(kept, "games,", len(cols["view"]), "rows", flush=True)
arrays = {k: np.array(v, dtype=np.int32 if k in ("game", "observer", "hidden_team") else np.uint8) for k, v in cols.items()}
arrays["team_names"] = np.array(sorted(teams, key=teams.get))
np.savez_compressed(sys.argv[1], **arrays)
print(f"{kept} games, {len(arrays['view'])} rows, {len(teams)} teams -> {sys.argv[1]} ({os.path.getsize(sys.argv[1]) / 1e6:.1f} MB)")
