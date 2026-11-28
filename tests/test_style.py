"""The learned move preference: what the network is shown, and how it reaches the search."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import fow  # noqa: E402,F401
import chess  # noqa: E402
import numpy as np  # noqa: E402

from fow.obscuro.stockfish_search import StockfishResult  # noqa: E402
from fow.obscuro.style import LOG_FLOOR, PLANES, UNSEEN, StyleNet, ViewMemory, encode  # noqa: E402
from referee import FowBoard, observation  # noqa: E402

_spec = importlib.util.spec_from_file_location("obscuro_bot_style", ROOT / "bots" / "obscuro" / "bot.py")
bot = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bot)

START_WHITE = observation(FowBoard(), chess.WHITE)
START_BLACK = observation(FowBoard(), chess.BLACK)


def view(pieces: dict[str, str], visible: str = "") -> str:
    """A view with ``pieces`` (square name to letter); squares named in ``visible`` are
    empty and in sight, every other square is hidden."""
    squares = ["?"] * 64
    for name in visible.split():
        squares[chess.parse_square(name)] = "-"
    for name, letter in pieces.items():
        squares[chess.parse_square(name)] = letter
    return "".join(squares)


def tiny_net(tmp_path: Path, to_scores: dict[str, float]) -> StyleNet:
    """A network without a tower whose score of a move is a number per square it goes to
    (named on the turned board)."""
    bias = np.zeros(64, dtype=np.float32)
    for name, score in to_scores.items():
        bias[chess.parse_square(name)] = score
    path = tmp_path / "style.npz"
    np.savez(path, blocks=np.array(0), channels=np.array(2),
             stem_w=np.zeros((2, PLANES, 3, 3), dtype=np.float32), stem_b=np.zeros(2, dtype=np.float32),
             move_w=np.zeros((64, 2), dtype=np.float32), move_b=bias)
    return StyleNet(path)


def test_both_colours_are_shown_the_board_from_the_movers_side() -> None:
    white, black = encode(START_WHITE, True), encode(START_BLACK, False)
    assert np.array_equal(white, black)  # the same picture: own pieces below, fog above
    assert white[chess.E1] == 6 and white[chess.E2] == 1 and white[chess.E4] == 0
    assert white[chess.E8] == UNSEEN


def test_a_piece_that_went_out_of_sight_is_remembered_until_its_square_is_seen_empty() -> None:
    memory = ViewMemory(True)
    memory.observe(view({"e1": "K", "d5": "n"}, "e4"))
    planes = memory.planes()
    assert planes[42:48].sum() == 0  # in sight: nothing to remember
    memory.observe(view({"e1": "K"}, "e4"))
    memory.observe(view({"e1": "K"}, "e4"))
    planes = memory.planes()
    knight, d5 = 42 + 1, divmod(chess.D5, 8)
    assert planes[knight][d5] == 1.0 and planes[42:48].sum() == 1.0
    assert planes[48][d5] == pytest.approx(2 / 20)  # two views out of sight
    memory.observe(view({"e1": "K"}, "e4 d5"))
    memory.observe(view({"e1": "K"}, "e4"))
    assert memory.planes()[42:48].sum() == 0  # seen empty, so forgotten


def test_the_last_three_views_are_shown_newest_first() -> None:
    memory = ViewMemory(True)
    memory.observe(view({"e1": "K"}))
    first = memory.planes()
    assert first[14 + UNSEEN].all() and first[28 + UNSEEN].all()  # no earlier views yet
    assert first[49].flat[0] == pytest.approx(1 / 60)             # our first move
    memory.observe(view({"e2": "K"}))
    memory.observe(view({"e2": "K", "e3": "p"}))
    planes = memory.planes()
    assert planes[0 + 7][divmod(chess.E3, 8)] == 1.0    # now: their pawn on e3
    assert planes[14 + 6][divmod(chess.E2, 8)] == 1.0   # after our move: king on e2
    assert planes[28 + 6][divmod(chess.E1, 8)] == 1.0   # before it: king on e1
    assert planes[49].flat[0] == pytest.approx(2 / 60)  # our second move


def test_a_capture_leaves_the_opponent_one_piece_fewer() -> None:
    memory = ViewMemory(True)
    seen = view({"e4": "P", "d5": "n", "f5": "p"})
    memory.observe(seen)
    assert memory.planes()[50:56, 0, 0].tolist() == [1, 1, 1, 1, 1, 1]
    memory.note_move(chess.Move.from_uci("e4d5"), seen)
    assert memory.counts == [8, 1, 2, 2, 1, 1]
    passing = view({"e5": "P"}, "d6")
    memory.note_move(chess.Move.from_uci("e5d6"), passing)  # en passant: the square is empty
    assert memory.counts == [7, 1, 2, 2, 1, 1]
    memory.note_move(chess.Move.from_uci("e5e6"), view({"e5": "P"}, "e6"))
    assert memory.counts == [7, 1, 2, 2, 1, 1]


def test_preferences_compare_the_offered_moves_with_the_favourite_among_them(tmp_path) -> None:
    net = tiny_net(tmp_path, {"e4": 2.0, "d4": 1.0, "a3": -50.0, "h3": 9.0})
    memory = ViewMemory(True)
    memory.observe(START_WHITE)
    moves = [chess.Move.from_uci(uci) for uci in ("d2d4", "e2e4", "a2a3")]
    assert net.preferences(memory, moves).tolist() == pytest.approx([-1.0, 0.0, LOG_FLOOR])
    # Black's moves are looked up on the turned board: e7e5 is e2e4 there.
    black = ViewMemory(False)
    black.observe(START_BLACK)
    replies = [chess.Move.from_uci(uci) for uci in ("d7d5", "e7e5")]
    assert net.preferences(black, replies).tolist() == pytest.approx([-1.0, 0.0])


class StubPool:
    restarts, restart_limit, failure, deaths = 0, 3, "stub", 0

    def ready_count(self) -> int:
        return 2

    def restart(self, deadline: float) -> int:
        return 0

    def close(self) -> None:
        pass


def played(agent, monkeypatch) -> dict:
    """What the Stockfish search was given for the agent's first move as White."""
    seen: dict = {}

    def fake_stockfish(pool, states, moves, side, budget, rng, repeat_counts=None, weights=None, **options):
        seen["options"], seen["moves"] = options, list(moves)
        return StockfishResult(moves[0], 0.0, 0.0, 1, 1, 1, (5, 5), False,
                               tuple(0.0 for _ in moves), tuple(0.0 for _ in moves))

    monkeypatch.setattr(bot, "stockfish_search", fake_stockfish)
    agent.reset(chess.WHITE, 180, 2)
    agent.pool = StubPool()
    agent.observe(START_WHITE)
    assert agent.act(100.0) is not None
    return seen


def test_the_search_gets_the_preference_times_the_weight_when_the_switch_is_on(tmp_path, monkeypatch) -> None:
    tiny_net(tmp_path, {"e4": 2.0, "d4": 1.0})
    agent = bot.ObscuroAgent(seed=1, max_states=200, move_time=0.3,
                             style_net=tmp_path / "style.npz", style_weight=0.5)
    seen = played(agent, monkeypatch)
    by_move = dict(zip((move.uci() for move in seen["moves"]), seen["options"]["style"]))
    assert by_move["e2e4"] == 0.0 and by_move["d2d4"] == pytest.approx(-0.5)
    assert by_move["a2a3"] == pytest.approx(-1.0)
    assert agent.style.counts == [8, 2, 2, 2, 1, 1] and agent.style.frames == 1


def test_without_the_switch_or_the_weights_the_search_is_called_as_before(tmp_path, monkeypatch, capsys) -> None:
    off = bot.ObscuroAgent(seed=1, max_states=200, move_time=0.3)
    assert played(off, monkeypatch)["options"] == {} and off.style is None
    tiny_net(tmp_path, {"e4": 2.0})
    zero = bot.ObscuroAgent(seed=1, max_states=200, move_time=0.3, style_net=tmp_path / "style.npz")
    assert played(zero, monkeypatch)["options"] == {} and zero.style_net is None
    missing = bot.ObscuroAgent(seed=1, max_states=200, move_time=0.3,
                               style_net=tmp_path / "none.npz", style_weight=0.5)
    assert "no style network" in capsys.readouterr().err
    assert played(missing, monkeypatch)["options"] == {}


def test_a_failing_preference_is_dropped_and_the_game_goes_on(tmp_path, monkeypatch, capsys) -> None:
    tiny_net(tmp_path, {"e4": 2.0})
    agent = bot.ObscuroAgent(seed=1, max_states=200, move_time=0.3,
                             style_net=tmp_path / "style.npz", style_weight=0.5)

    def broken(memory, moves):
        raise RuntimeError("broken network")

    monkeypatch.setattr(agent.style_net, "preferences", broken)
    assert played(agent, monkeypatch)["options"] == {}
    assert agent.style is None and "style preference failed" in capsys.readouterr().err
