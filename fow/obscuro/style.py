"""A move preference learned from a cautious team's public games.

The Stockfish search values a move by its average over the positions we might be in, and
among moves of nearly the same value it often takes the one that sends a piece forward
without a guard. A small network, trained to predict the moves of the arena's most
cautious strong team from what that team saw, is used to choose between such moves: the
search's value of a move is lowered a little for every step the network finds it less
likely than its favourite. It never sees the true board, only our own views.

The network is a residual tower of 3x3 convolutions on the 8x8 board, run here with NumPy
alone (the weights come with batch norm already folded in). What it is shown must be
built exactly as it was for training, so ``ViewMemory`` mirrors the code that made the
training set, including how long a remembered piece has been out of sight.
"""
from __future__ import annotations

from pathlib import Path
from typing import Sequence

import chess
import numpy as np

UNSEEN = 13                       # square code: not visible
START_COUNTS = (8, 2, 2, 2, 1, 1)  # the opponent's pawns, knights, bishops, rooks, queens, kings
COUNT_SCALE = np.array(START_COUNTS[:1] + (2, 2, 2, 1, 1), dtype=np.float32)
PLANES = 14 * 3 + 6 + 1 + 1 + 6
LOG_FLOOR = -6.0                  # a move is never counted as less likely than this
_ORDER = "PNBRQK"


def turned(square: int, white: bool) -> int:
    """The square as the network sees it: the mover always plays up the board."""
    return square if white else square ^ 56


def encode(view: str, white: bool) -> np.ndarray:
    """64 codes for one of our views: 0 empty and visible, 1-6 our P N B R Q K,
    7-12 the opponent's, 13 not visible."""
    codes = np.empty(64, dtype=np.uint8)
    for square, char in enumerate(view):
        if char == "-":
            code = 0
        elif char == "?":
            code = UNSEEN
        else:
            code = 1 + _ORDER.index(char.upper()) + (0 if char.isupper() == white else 6)
        codes[turned(square, white)] = code
    return codes


class ViewMemory:
    """What the network is shown before a move of ours: the last three views, the
    opponent's pieces last seen on squares that are hidden now, and how many it has left."""

    def __init__(self, white: bool):
        self.white = white
        self.views: list[np.ndarray] = []   # the last three, newest last
        self.frames = 0                     # views received
        self.seen = np.zeros(64, dtype=np.uint8)  # the opponent's piece last seen there (1-6)
        self.age = np.zeros(64, dtype=np.int32)   # views since, while the square was hidden
        self.counts = list(START_COUNTS)

    def observe(self, view: str) -> None:
        codes = encode(view, self.white)
        enemy = (codes >= 7) & (codes <= 12)
        self.seen[enemy] = codes[enemy] - 6
        self.age[enemy] = 0
        self.seen[codes <= 6] = 0  # the square is in view and holds no piece of theirs
        waiting = (codes == UNSEEN) & (self.seen > 0)
        self.age[waiting] = np.minimum(self.age[waiting] + 1, 255)
        self.views = (self.views + [codes])[-3:]
        self.frames += 1

    def note_move(self, move: chess.Move, view: str) -> None:
        """Our own move, with the view it was chosen from: a capture leaves the opponent
        one piece fewer."""
        target = view[move.to_square]
        if target not in "-?":
            self.counts[_ORDER.index(target.upper())] -= 1
        elif (view[move.from_square] in "Pp"
              and chess.square_file(move.from_square) != chess.square_file(move.to_square)):
            self.counts[0] -= 1  # en passant

    def planes(self) -> np.ndarray:
        """(PLANES, 8, 8) input for the move we are about to choose."""
        blank = np.full(64, UNSEEN, dtype=np.uint8)
        current = self.views[-1]
        after = self.views[-2] if self.frames >= 2 else blank
        before = self.views[-3] if self.frames >= 3 else blank
        hidden = current == UNSEEN
        out = np.zeros((PLANES, 64), dtype=np.float32)
        squares = np.arange(64)
        for offset, codes in ((0, current), (14, after), (28, before)):
            out[offset + codes, squares] = 1.0
        seen = np.where(hidden, self.seen, 0)
        out[42 + seen[seen > 0] - 1, squares[seen > 0]] = 1.0
        out[48] = np.minimum(np.where(hidden, self.age, 0) / 20.0, 1.0)
        out[49] = min(min((self.frames + 1) // 2, 255) / 60.0, 1.0)
        # Never below zero: a capture of a promoted piece would take a count there, and the
        # training sets, which count the pieces that really exist, never went below it.
        out[50:56] = (np.maximum(np.array(self.counts, dtype=np.float32), 0.0) / COUNT_SCALE)[:, None]
        return out.reshape(PLANES, 8, 8)


def _conv3(x: np.ndarray, weight: np.ndarray, bias: np.ndarray) -> np.ndarray:
    padded = np.pad(x, ((0, 0), (1, 1), (1, 1)))
    windows = np.lib.stride_tricks.sliding_window_view(padded, (3, 3), axis=(1, 2))  # (C, 8, 8, 3, 3)
    return np.tensordot(weight, windows, axes=([1, 2, 3], [0, 3, 4])) + bias[:, None, None]


class StyleNet:
    """The trained network, loaded from the arrays its export wrote."""

    def __init__(self, path: Path | str):
        with np.load(path) as arrays:
            self.arrays = {name: arrays[name] for name in arrays.files}
        self.blocks = int(self.arrays["blocks"])

    def scores(self, planes: np.ndarray) -> np.ndarray:
        """4,096 move scores, index ``from * 64 + to`` on the turned board."""
        a = self.arrays
        h = np.maximum(_conv3(planes, a["stem_w"], a["stem_b"]), 0.0)
        for i in range(self.blocks):
            y = np.maximum(_conv3(h, a[f"block{i}_a_w"], a[f"block{i}_a_b"]), 0.0)
            h = np.maximum(h + _conv3(y, a[f"block{i}_b_w"], a[f"block{i}_b_b"]), 0.0)
        to_scores = np.tensordot(a["move_w"], h, axes=1) + a["move_b"][:, None, None]  # (to, 8, 8)
        return to_scores.reshape(64, 64).T.reshape(4096)

    def preferences(self, memory: ViewMemory, moves: Sequence[chess.Move]) -> np.ndarray:
        """For each of ``moves``, how much less likely the network finds it than its
        favourite among them: 0 for the favourite, negative for the rest (natural log of
        the odds, not below ``LOG_FLOOR``)."""
        scores = self.scores(memory.planes())
        index = [turned(move.from_square, memory.white) * 64 + turned(move.to_square, memory.white)
                 for move in moves]
        chosen = scores[index]
        return np.maximum(chosen - chosen.max(), LOG_FLOOR)
