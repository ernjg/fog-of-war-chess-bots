"""A belief over the opponent's hidden pieces, learned from the arena's public games.

The exact position set says which positions are possible; the weights say which are
likely. v4 takes the weights from Stockfish's one-ply judgement of the opponent's moves,
which rates a check from a square we cannot see as a poor move when here it is a strong
one. This model instead learned, from replays in which the true boards are known, where
the opponent's pieces really stand given what we see: for every square we cannot see, the
odds of each piece being there. A position's score is the sum of those log odds over its
hidden squares, and its weight is exp(tau * score). The net is the style net's tower
(fow/obscuro/style.py) with a 7-way head per square; the input planes are ViewMemory's,
built exactly as in training.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from .style import UNSEEN, ViewMemory, _conv3, turned

CLASSES = 7  # nothing, then the opponent's P N B R Q K


class BeliefNet:
    """The trained net, run with NumPy from the arrays its export wrote."""

    def __init__(self, path: Path | str):
        with np.load(path) as arrays:
            self.arrays = {name: arrays[name] for name in arrays.files}
        self.blocks = int(self.arrays["blocks"])

    def log_probs(self, planes: np.ndarray) -> np.ndarray:
        """(7, 64) log-probabilities on the turned board, index = class, turned square."""
        a = self.arrays
        h = np.maximum(_conv3(planes, a["stem_w"], a["stem_b"]), 0.0)
        for i in range(self.blocks):
            y = np.maximum(_conv3(h, a[f"block{i}_a_w"], a[f"block{i}_a_b"]), 0.0)
            h = np.maximum(h + _conv3(y, a[f"block{i}_b_w"], a[f"block{i}_b_b"]), 0.0)
        logits = a["hidden_w"] @ h.reshape(h.shape[0], 64) + a["hidden_b"][:, None]
        logits -= logits.max(axis=0, keepdims=True)
        return logits - np.log(np.exp(logits).sum(axis=0, keepdims=True))


def prior_table(net: BeliefNet, memory: ViewMemory) -> np.ndarray:
    """(64, 7) log odds in real-square order a1..h8, for the view the memory holds last:
    what the position-set helper's ``prior`` command and Belief.apply_prior take."""
    logp = net.log_probs(memory.planes())  # (7, 64) turned
    table = np.empty((64, CLASSES), dtype=np.float64)
    for square in range(64):
        table[square] = logp[:, turned(square, memory.white)]
    return table


def state_score(board, side, obs: str, table: np.ndarray) -> float:
    """The sum of the table's log odds over the squares hidden in ``obs``, for one board:
    what the helper computes in C++ (the Python belief's version)."""
    them = not side
    total = 0.0
    for square, char in enumerate(obs):
        if char != "?":
            continue
        piece = board.piece_at(square)
        cls = piece.piece_type if piece is not None and piece.color == them else 0
        total += table[square, cls]
    return total


__all__ = ["BeliefNet", "ViewMemory", "UNSEEN", "prior_table", "state_score"]
