"""The belief net's weighting: the Python belief and the C++ helper agree, and the table is
built in the square order the helper expects."""
import math
import os
import random
import subprocess
import sys
import time
from pathlib import Path

import chess
import numpy as np
import pytest

import fow  # noqa: F401
from referee import FowBoard, observation
from fow.obscuro.belief import Belief
from fow.obscuro.position_set import PositionSet
from fow.obscuro.prior import CLASSES, state_score
from fow.obscuro.style import ViewMemory

START_WHITE = "RNBQKBNRPPPPPPPP----------------????????????????????????????????"


def _table(rng: random.Random) -> np.ndarray:
    table = np.array([[rng.uniform(-4, 0) for _ in range(CLASSES)] for _ in range(64)])
    return table


def _after_e4() -> tuple[FowBoard, str]:
    """The board after 1. e4, and White's view of it (the opponent has not moved yet)."""
    board = FowBoard()
    board.push_uci("e2e4")
    return board, observation(board, chess.WHITE)


def test_state_score_counts_hidden_opponent_pieces_only():
    board, _ = _after_e4()
    board.push_uci("d7d5")
    board.push_uci("a2a3")  # White's turn done: now Black's pawn stands on d5
    obs = observation(board, chess.WHITE)
    assert obs[chess.D5] == "p"  # in view: the e4 pawn attacks d5
    board.pop(); board.pop(); board.push_uci("g8f6")
    obs = observation(board, chess.WHITE)
    assert obs[chess.F6] == "?"
    table = np.zeros((64, CLASSES))
    table[chess.F6, chess.KNIGHT] = 2.0   # hidden knight: counts
    table[chess.E4, 0] = 5.0               # our own pawn, visible: does not count
    table[chess.A7, chess.PAWN] = 1.0      # hidden pawn: counts
    assert state_score(board, chess.WHITE, obs, table) == pytest.approx(3.0)


def test_python_belief_weights_follow_the_table():
    rng = random.Random(3)
    _, view = _after_e4()
    belief = Belief(chess.WHITE, 1500, rng)
    belief.observe(START_WHITE)
    belief.observe(view, own_move=chess.Move.from_uci("e2e4"))
    belief.observe(view)  # the opponent moved out of sight: 20 states
    assert len(belief.states) > 1  # the opponent moved out of sight
    table = _table(rng)
    belief.apply_prior(table, 1.0, True, view)
    scores = [state_score(s, chess.WHITE, view, table) for s in belief.states]
    top = max(scores)
    expected = [math.exp(sc - top) for sc in scores]
    assert belief.weighted
    assert belief.weights == pytest.approx(expected, rel=1e-9)


@pytest.fixture(scope="module")
def helper(tmp_path_factory):
    src = Path(__file__).resolve().parents[1] / "bots" / "obscuro" / "positions.cpp"
    binary = tmp_path_factory.mktemp("helper") / "positions"
    env = dict(os.environ)
    sdk = "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk"
    if sys.platform == "darwin" and os.path.isdir(sdk):
        env.setdefault("SDKROOT", sdk)
    try:
        subprocess.run(["c++", "-O2", "-std=c++17", "-o", str(binary), str(src)], check=True, env=env,
                       capture_output=True, timeout=300)
    except (OSError, subprocess.CalledProcessError) as error:
        pytest.skip(f"no C++ compiler: {error}")
    return binary


def test_helper_and_python_agree(helper):
    rng = random.Random(5)
    _, view = _after_e4()
    pset = PositionSet(chess.WHITE, [str(helper)], 200000, random.Random(5))
    try:
        pset.observe(START_WHITE)
        pset.observe(view, own_move=chess.Move.from_uci("e2e4"))
        pset.observe(view)
        assert len(pset) > 1  # the opponent moved out of sight
        table = _table(rng)
        pset.apply_prior(table, 0.7, True, view)
        assert pset.weighted
        by_fen = {s.board_fen(): w for s, w in zip(pset.states, pset.weights, strict=True)}
        scores = {s.board_fen(): state_score(s, chess.WHITE, view, table) for s in pset.states}
        top = max(scores.values())
        for fen, w in by_fen.items():
            assert w == pytest.approx(math.exp(0.7 * (scores[fen] - top)), rel=1e-3)
    finally:
        pset.close()


def test_multiply_keeps_old_weights(helper):
    rng = random.Random(7)
    _, view = _after_e4()
    pset = PositionSet(chess.WHITE, [str(helper)], 200000, random.Random(7))
    try:
        pset.observe(START_WHITE)
        pset.observe(view, own_move=chess.Move.from_uci("e2e4"))
        pset.observe(view)
        t1, t2 = _table(rng), _table(rng)
        pset.apply_prior(t1, 1.0, True, view)
        first = {s.board_fen(): w for s, w in zip(pset.states, pset.weights, strict=True)}
        pset.apply_prior(t2, 1.0, False, view)
        second = {s.board_fen(): w for s, w in zip(pset.states, pset.weights, strict=True)}
        s2 = {s.board_fen(): state_score(s, chess.WHITE, view, t2) for s in pset.states}
        top2 = max(s2.values())
        for fen in first:
            assert second[fen] == pytest.approx(first[fen] * math.exp(s2[fen] - top2), rel=1e-3)
        # the factor is for this turn only: applying it again changes nothing
        pset.apply_prior(t2, 1.0, False, view)
        again = {s.board_fen(): w for s, w in zip(pset.states, pset.weights, strict=True)}
        assert again == pytest.approx(second, rel=1e-3)
        belief = Belief(chess.WHITE, 1500, random.Random(7))
        belief.observe(START_WHITE)
        belief.observe(view, own_move=chess.Move.from_uci("e2e4"))
        belief.observe(view)
        belief.apply_prior(t1, 1.0, True, view)
        belief.apply_prior(t2, 1.0, False, view)
        belief.apply_prior(t2, 1.0, False, view)
        mine = {s.board_fen(): w for s, w in zip(belief.states, belief.weights, strict=True)}
        scale = max(mine.values()) / max(second.values())
        for fen in second:
            assert mine[fen] / scale == pytest.approx(second[fen], rel=1e-3)
    finally:
        pset.close()


def test_report_only_mode_leaves_weights_alone(helper):
    rng = random.Random(9)
    _, view = _after_e4()
    pset = PositionSet(chess.WHITE, [str(helper)], 200000, random.Random(9))
    try:
        pset.observe(START_WHITE)
        pset.observe(view, own_move=chess.Move.from_uci("e2e4"))
        pset.observe(view)
        table = _table(rng)
        before = dict(zip((s.board_fen() for s in pset.states), pset.weights, strict=True))
        numbers = " ".join(f"{v:.4f}" for v in table.reshape(-1))
        sent = np.round(table, 4)  # what the helper gets
        header, rows = pset.helper.ask(f"prior 1 1 2 {view} {numbers}", time.monotonic() + 5)
        assert header.startswith("scores ") and len(rows) == len(pset)
        _, dumped = pset.helper.ask(f"dump {len(pset)}", time.monotonic() + 5)
        for row, state_row in zip(rows, dumped, strict=True):
            _, score, attacked = row.split()
            _, weight, fen = state_row.split(" ", 2)
            board = FowBoard(fen)
            assert float(score) == pytest.approx(state_score(board, chess.WHITE, view, sent), abs=1e-5)
            king = board.king(chess.WHITE)
            assert (attacked == "1") == board.is_attacked_by(chess.BLACK, king)
            assert float(weight) == pytest.approx(before[board.board_fen()])
        assert not pset.weighted
    finally:
        pset.close()


def test_mix_floors_the_factor(helper):
    """With mix below 1 the factor is (1 - mix) + mix * exp(tau * (score - best)): the helper
    and the Python belief agree, and no state loses more than 1 / (1 - mix)."""
    rng = random.Random(11)
    _, view = _after_e4()
    pset = PositionSet(chess.WHITE, [str(helper)], 200000, random.Random(11))
    try:
        pset.observe(START_WHITE)
        pset.observe(view, own_move=chess.Move.from_uci("e2e4"))
        pset.observe(view)
        assert len(pset) > 1
        table = _table(rng)
        pset.apply_prior(table, 0.7, True, view, mix=0.8)
        by_fen = {s.board_fen(): w for s, w in zip(pset.states, pset.weights, strict=True)}
        scores = {s.board_fen(): state_score(s, chess.WHITE, view, table) for s in pset.states}
        top = max(scores.values())
        for fen, score in scores.items():
            assert by_fen[fen] == pytest.approx(0.2 + 0.8 * math.exp(0.7 * (score - top)), rel=1e-3, abs=1e-6)
        assert min(by_fen.values()) >= 0.2 - 1e-9 and max(by_fen.values()) == pytest.approx(1.0)
    finally:
        pset.close()
    belief = Belief(chess.WHITE, 200000, random.Random(11))
    belief.observe(START_WHITE)
    belief.observe(view, own_move=chess.Move.from_uci("e2e4"))
    belief.observe(view)
    belief.apply_prior(table, 0.7, True, view, mix=0.8)
    assert min(belief.weights) >= 0.2 - 1e-9 and max(belief.weights) == pytest.approx(1.0)
