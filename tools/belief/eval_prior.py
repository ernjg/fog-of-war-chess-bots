"""Replay our side of arena games through the real belief machinery and compare ways of
weighting the exact position set, against the true boards.

At each of our decisions the full set is dumped with the weights v4 gives it (the Stockfish
opponent model, recursive). From the same dump: equal weights, the belief net alone at
several tau, and v4's weights times the net's. For each: is the true position in the set,
what probability does the weighting give it, and how well calibrated is the probability
that our king is attacked (the loss mode), i.e. predicted mass on king-attacked states
against whether it really was attacked.

  eval_prior.py <net.npz> <out.json> <max games> <replay file or dir> ...
"""
import glob, gzip, json, math, os, sys, time
REPO = "/Users/sammykrem/Desktop/fow-v4-improved"
S = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, REPO); sys.path.insert(0, REPO + "/bots/obscuro")
import fow  # noqa
import chess, numpy as np
import bot as botmod
from referee import FowBoard
from fow.obscuro.prior import BeliefNet, prior_table, state_score
from fow.obscuro.style import ViewMemory
from pathlib import Path
TEAM = os.environ.get("FOW_EVAL_TEAM", "e8915d7524054718ab675bc9ba14da0a")  # Magnus Monte Carlsen; a bot name for local replays
ENGINE = Path(REPO + "/bots/obscuro/stockfish/src/stockfish"); POSITIONS = Path(REPO + "/bots/obscuro/positions")
TAUS = (0.15, 0.3, 0.5, 0.75, 1.0)
MIX = 0.2  # share of the weight spread equally, as the Stockfish model does with its 20%
# floor variants: the net's factor is (1 - m) + m * exp(tau * (score - top)), so no state loses more
# than 1 / (1 - m) against the state the net likes best (guards the tail where the net is confidently wrong)
FLOORS = ((0.3, 0.8), (0.3, 0.9), (0.5, 0.8), (0.5, 0.9), (1.0, 0.8), (1.0, 0.9))
net_path, out_path, max_games = sys.argv[1], sys.argv[2], int(sys.argv[3])
paths = []
for arg in sys.argv[4:]:
    paths += sorted(glob.glob(os.path.join(arg, "*.json*"))) if os.path.isdir(arg) else [arg]
net = BeliefNet(net_path)
def load(path):
    with (gzip.open(path, "rt") if path.endswith(".gz") else open(path)) as f: return json.load(f)
def placement(text):  # a 64-char board string -> piece placement comparable with a FowBoard
    return text
def board_text(b):
    return "".join(b.piece_at(s).symbol() if b.piece_at(s) else "-" for s in range(64))
records = []; games = 0; began = time.monotonic()
agent = botmod.ObscuroAgent(1, 1500, None, ENGINE, 2, weigh_belief=True, positions=POSITIONS)
try:
    for path in paths:
        if games >= max_games: break
        d = load(path)
        if TEAM not in (d.get("whitePlayerId"), d.get("blackPlayerId"), d.get("white"), d.get("black")): continue
        white = TEAM in (d.get("whitePlayerId"), d.get("white")); side = chess.WHITE if white else chess.BLACK; key = "white" if white else "black"
        fr = d["frames"]
        if len(fr) < 6: continue
        games += 1
        agent.reset(white, 180, 2); memory = ViewMemory(white)
        for i in range(len(fr) - 1):
            obs = fr[i][key]
            agent.observe(obs); memory.observe(obs)
            ours = ((i + 1) % 2 == 1) == white
            if not ours: continue
            mv = chess.Move.from_uci(fr[i + 1]["move"])
            truth = fr[i]["board"]
            # the full set with v4's weights, then the net's score of every state (report only)
            try:
                _, rows = agent.belief.helper.ask("dump 200000", time.monotonic() + 30)
                table = prior_table(net, memory)
                numbers = " ".join(f"{v:.4f}" for v in table.reshape(-1))
                _, srows = agent.belief.helper.ask(f"prior 1 1 2 {obs} {numbers}", time.monotonic() + 30)
            except Exception as e:
                print("helper failed", e); rows = []
            if rows and len(srows) == len(rows):
                n = len(rows)
                w_sf = np.fromiter((float(r.split(" ", 2)[1]) for r in rows), float, n)
                fens = [r.split(" ", 2)[2].split(" ", 1)[0] for r in rows]
                scores = np.fromiter((float(r.split()[1]) for r in srows), float, n)
                attacked = np.fromiter((r.split()[2] == "1" for r in srows), bool, n)
                tboard = chess.Board(None)
                for sq, ch in enumerate(truth):
                    if ch != "-": tboard.set_piece_at(sq, chess.Piece.from_symbol(ch))
                true_fen = tboard.board_fen()
                true_idx = next((k for k, f in enumerate(fens) if f == true_fen), None)
                tk = tboard.king(side); really = bool(tk is not None and tboard.is_attacked_by(not side, tk))
                def summarize(w):
                    w = np.maximum(w, 0); tot = w.sum()
                    if tot <= 0: w = np.ones(n); tot = float(n)
                    p_true = float(w[true_idx] / tot) if true_idx is not None else 0.0
                    return {"p_true": p_true, "p_att": float(w[attacked].sum() / tot), "ess": float(tot * tot / max((w * w).sum(), 1e-300))}
                schemes = {"uniform": summarize(np.ones(n)), "sf": summarize(w_sf)}
                top = scores.max()
                for tau in TAUS:
                    w_net = np.exp(tau * (scores - top)); w_net /= w_net.sum()
                    mixed = (1 - MIX) * w_net + MIX / n
                    schemes[f"net{tau}"] = summarize(w_net); schemes[f"sf*net{tau}"] = summarize(w_sf * w_net)
                    schemes[f"mix{tau}"] = summarize(mixed); schemes[f"sf*mix{tau}"] = summarize(w_sf * mixed)
                for tau, m in FLOORS:
                    floored = (1 - m) + m * np.exp(tau * (scores - top))
                    schemes[f"sf*floor{tau}/{m}"] = summarize(w_sf * floored)
                records.append({"game": d["id"], "ply": i + 1, "n": n, "exact": bool(getattr(agent.belief, "exact", True)),
                                "in_set": true_idx is not None, "really_attacked": really, "schemes": schemes})
            agent.last_move = mv  # what act() would have set
        print(f"game {games} {d['id']} done, {len(records)} decisions, {time.monotonic() - began:.0f}s", flush=True)
        json.dump(records, open(out_path, "w"))
finally:
    agent.close()
json.dump(records, open(out_path, "w"))
print("wrote", len(records), "decisions from", games, "games")
