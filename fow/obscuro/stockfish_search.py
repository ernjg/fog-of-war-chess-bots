"""Move choice with Stockfish: score our moves on sampled belief states and average.

On each sampled position Stockfish searches every orthodox-legal move (MultiPV), which
gives each of our moves a value there. A move that leaves our king capturable on that
position is an immediate loss instead. The move with the best average is played. Where
the belief has weights, the positions are drawn in proportion to them.

Stockfish plays the opponent with full knowledge of each sampled position. The depth-2
PCFR+ search ends up modelling the opponent the same way (two different belief states
never look alike to the opponent, who always sees its own pieces), but this looks several
plies further and uses a real evaluation.

One thing that opponent cannot do here is see everything. With the ``ambush`` switch a
move is also credited with the chance that it wins on the spot, by attacking the king
from where the opponent cannot see the attacker (see ``ambush_chance``).
"""
from __future__ import annotations

import math
import random
import time
from collections.abc import Sequence
from dataclasses import dataclass

import chess
import numpy as np

import fow  # noqa: F401  (puts the starter kit on sys.path)
from referee import FowBoard

from .engine import EnginePool, Job, mate_value
from .rules import side_to_move_wins
from .search import choose_action

MAX_ROOTS = 64             # belief states Stockfish scores per move
SCAN_STATES = 256          # belief states checked for moves that lose the king at once
SCAN_SHARE = 0.1           # of the budget, at most, for that check
MAX_DEPTH = 12
MIN_SLICE = 0.02           # seconds of search per position, at least
MAX_SLICE = 1.0            # and at most: with few states left, bank the time instead
RESERVE = 0.06             # seconds kept back for stopping the engines and choosing
MIN_ENGINE_SECONDS = 0.05
DRAW = 0.0
# A belief state in which our king is attacked counts this many times. An opponent who can
# attack our king out of sight usually does, more often than the belief allows for: over
# 1,053 recorded decisions without weights, when a small share of states had the king
# attacked it really was attacked about six times as often as that share. (1,965 decisions
# from later games put it near 4.5.) With a weighted belief the share is closer to the
# truth, since the weights favour the moves Stockfish likes, and 2 would match the number
# of kings lost over 2,675 replayed decisions. The 6 is kept all the same: the choice of
# move hardly depends on it there, and the weights judge a check from an unseen square as
# ordinary chess would, a poor move if it can be blocked, when here it is a strong one.
ATTACKED_WEIGHT = 6.0
# For the blunder weight (see weigh): a move counts as a blunder on a state when its value
# there is this far below the best move's. 0.3 is about the loss of a knight from a level
# position.
BLUNDER_DROP = 0.3
# For the hang penalty (see hangs and weigh): the pieces it looks at, what the pieces are
# worth in points, and the loss in points from which a move counts as hanging the piece.
HANG_PIECES = (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN)
PIECE_POINTS = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}
HANG_LOSS = 2
# For the ambush chance (see ambush_chance): how often the reply to an attack on the king
# that the defender could not see left the king to be taken. Fitted (log odds) on 11,823
# such attacks in 7,940 public arena games, where the reply lost the king 28% of the time,
# against 13% when the defender saw an attacker and 80% had it moved at random. In 1,000
# local games of this bot against itself the same attacks won 17%, about 0.6 of what
# these numbers say.
AMBUSH_BASE = -2.676
AMBUSH_FROM_PLY = ((71, 1.323), (41, 1.195), (21, 0.411))  # later in the game it works more often
AMBUSH_ORIGIN_SEEN = -1.072  # the defender saw the piece before it moved, and saw it leave
AMBUSH_HEAVY = 0.600         # a rook or a queen attacks
AMBUSH_NEAR = 0.428          # from two squares away
AMBUSH_UNCOVERED = 0.526     # the piece that moved only opened the line
WIN, LOSS = 1.0, -1.0


@dataclass(frozen=True)
class MoveClasses:
    """Indices into our candidate moves, split by what they are on one position."""
    legal: tuple[int, ...]     # orthodox-legal: Stockfish scores these
    suicide: tuple[int, ...]   # our king can be captured after the move
    fow_only: tuple[int, ...]  # castling out of or through attack: legal only in Fog of War,
    #                            and the king is safe where it lands


@dataclass(frozen=True)
class StockfishResult:
    move: chess.Move
    value: float
    risk: float                      # weighted share of scanned states where it loses the king
    scanned: int
    sampled: int                     # states sent to the engine
    roots: int                       # states it scored completely
    depth: tuple[int, int] | None    # shallowest and deepest completed search
    repeat_avoided: bool
    values: tuple[float, ...]        # the average for each of our moves, in their order
    risks: tuple[float, ...]         # and the share of scanned states where each loses the king
    ambush: float = 0.0              # the chance it was credited with of winning at once


def king_capturable_after(board: FowBoard, move: chess.Move) -> bool:
    """Whether playing ``move`` leaves the mover's king capturable (an immediate loss)."""
    board.push(move)
    try:
        return side_to_move_wins(board)
    finally:
        board.pop()


def classify(board: FowBoard, moves: Sequence[chess.Move]) -> MoveClasses | None:
    """Split our candidate ``moves`` on one possible position.

    None if the position contradicts what we know: a candidate cannot be played there, or
    we could already capture the king (the game would be over).
    """
    if side_to_move_wins(board) or not set(board.generate_pseudo_legal_moves()).issuperset(moves):
        return None
    # For every move except castling, "orthodox-legal" is exactly "our king is not attacked
    # afterwards". FowBoard generates castling without attack tests, and python-chess
    # trusts the generator there, so castling is asked of the orthodox generator directly.
    orthodox = set(board.generate_legal_moves())
    orthodox_castling = set(chess.Board.generate_castling_moves(board))
    legal, suicide, fow_only = [], [], []
    for index, move in enumerate(moves):
        if board.is_castling(move):
            if move in orthodox_castling:
                legal.append(index)
            elif king_capturable_after(board, move):
                suicide.append(index)
            else:
                fow_only.append(index)
        elif move in orthodox:
            legal.append(index)
        else:
            suicide.append(index)
    return MoveClasses(tuple(legal), tuple(suicide), tuple(fow_only))


def hangs(board: chess.Board, move: chess.Move) -> bool:
    """Whether ``move`` puts a piece where the opponent can take it at a loss.

    Pawns and the king are not looked at. Counted in points, on this position alone: the
    piece moved, less what it captures, less the cheapest piece that can take it if one
    of ours can take back. A loss of HANG_LOSS points or more is a hang, so a rook that a
    bishop can take is one even when we take back, and a rook for a rook is not. A king
    that could only take a guarded piece does not count, since it would be captured
    itself.
    """
    piece = board.piece_type_at(move.from_square)
    if piece not in HANG_PIECES:
        return False
    side, target = board.turn, move.to_square
    origin_bit, target_bit = chess.BB_SQUARES[move.from_square], chess.BB_SQUARES[target]
    occupied = (board.occupied & ~origin_bit) | target_bit  # the board after the move
    takers = board.attackers_mask(not side, target, occupied) & ~target_bit
    if not takers:
        return False
    loss = PIECE_POINTS[piece] - PIECE_POINTS.get(board.piece_type_at(target), 0)
    if board.attackers_mask(side, target, occupied) & ~origin_bit:  # we can take back
        cheapest = min(board.piece_type_at(square) for square in chess.scan_forward(takers))
        if cheapest == chess.KING:
            return False
        loss -= PIECE_POINTS[cheapest]
    return loss >= HANG_LOSS


def ambush_chance(board: FowBoard, move: chess.Move, ply: int) -> float:
    """The chance that ``move`` wins at once on this position, by attacking the king from
    where the opponent cannot see it. 0 unless the opponent's king is attacked after the
    move and no piece of the opponent's could move to the square of any attacker, which
    is exactly when it sees none of them. It is then told nothing: it has to guess that
    its king is attacked, and a reply that leaves the king there loses the game.

    The chance is what such attacks won in the arena's public games (see AMBUSH_BASE),
    by the ``ply`` of the move and the kind of attack. It does not ask whether our own
    king survives the move, which the caller knows already.
    """
    side = board.turn
    king = board.king(not side)
    origin, target = move.from_square, move.to_square
    if king is None or target == king:
        return 0.0
    # Most moves cannot attack the king whatever else is on the board: only one from or to
    # a line through the king, a knight's jump away from it, en passant or castling can.
    if not (chess.BB_RAYS[origin][king] or chess.BB_RAYS[target][king]
            or chess.BB_KNIGHT_ATTACKS[target] & chess.BB_SQUARES[king]
            or target == board.ep_square or board.is_castling(move)):
        return 0.0
    origin_seen = bool(board.attackers_mask(not side, origin))
    board.push(move)
    try:
        attackers = board.attackers_mask(side, king)
        if not attackers:
            return 0.0
        squares = list(chess.scan_forward(attackers))
        if any(board.attackers_mask(not side, square) for square in squares):
            return 0.0
        odds = AMBUSH_BASE + next((term for start, term in AMBUSH_FROM_PLY if ply >= start), 0.0)
        if origin_seen:
            odds += AMBUSH_ORIGIN_SEEN
        if attackers & (board.rooks | board.queens):
            odds += AMBUSH_HEAVY
        if min(chess.square_distance(square, king) for square in squares) == 2:
            odds += AMBUSH_NEAR
        if not attackers & chess.BB_SQUARES[target]:
            odds += AMBUSH_UNCOVERED
    finally:
        board.pop()
    return 1.0 / (1.0 + math.exp(-odds))


def no_safe_reply(board: FowBoard) -> bool:
    """The side to move loses whatever it plays: every move leaves its king capturable, or
    it has none. Checkmate and stalemate both come to this in Fog of War, unless castling
    (allowed out of check here) still gets the king to safety."""
    # Every move is tried, rather than asking python-chess for a legal one: it takes
    # FowBoard's castling for legal even where the king lands on an attacked square.
    return all(king_capturable_after(board, move) for move in board.generate_pseudo_legal_moves())


def engine_accepts(board: chess.Board) -> bool:
    """Whether Stockfish 19 will take this position.

    It exits on a position that fails the checks of its ``Position::set``, mirrored here.
    Positions reached by play always pass; a repaired belief state may not.
    """
    if board.pawns & (chess.BB_RANK_1 | chess.BB_RANK_8):
        return False
    for color in chess.COLORS:
        own = board.occupied_co[color]
        if chess.popcount(board.kings & own) != 1:
            return False
        pawns = chess.popcount(board.pawns & own)
        promoted = (max(chess.popcount(board.knights & own) - 2, 0)
                    + max(chess.popcount(board.bishops & own) - 2, 0)
                    + max(chess.popcount(board.rooks & own) - 2, 0)
                    + max(chess.popcount(board.queens & own) - 1, 0))
        if pawns > 8 or promoted > 8 - pawns:
            return False
    if board.fullmove_number > 100000:
        return False
    return not side_to_move_wins(board)  # "King can be captured"


def engine_fen(board: chess.Board) -> str:
    """FEN for the engine, with a fifty-move clock it can use.

    A state's clock below 100 is that state's own count and is passed on: at 99 Stockfish
    rightly scores every quiet move as the draw the referee would declare. A clock of 100
    or more cannot be the real one (the game would be over); it only says that the
    opponent moved a pawn out of our sight at some point. Passed on as it is, or as 99,
    it would turn every quiet move into a draw, so it is replaced by the largest clock
    that keeps the draw beyond what the search can reach.
    """
    fields = board.fen().split(" ")
    clock = board.halfmove_clock
    fields[4] = str(max(clock, 0) if clock < 100 else 99 - MAX_DEPTH)
    return " ".join(fields)


@dataclass
class _Root:
    state: FowBoard
    classes: MoveClasses
    wins: list[int]  # our moves after which the opponent has no safe reply


def _prepare_root(state: FowBoard, classes: MoveClasses, our_moves: Sequence[chess.Move]
                  ) -> tuple[_Root, list[tuple[Job, int]]] | None:
    """The engine jobs for one belief state, each with the move index it scores (-1 for the
    state itself, which scores every orthodox-legal move). None if the engine cannot take it."""
    if not engine_accepts(state):
        return None
    root = _Root(state, classes, [])
    jobs: list[tuple[Job, int]] = []
    if classes.legal:
        jobs.append((Job(engine_fen(state), MAX_DEPTH), -1))
    for index in classes.fow_only:
        # Stockfish cannot play this move, so it scores the position after it instead.
        child = state.copy(stack=False)
        child.push(our_moves[index])
        if no_safe_reply(child):
            root.wins.append(index)
        elif engine_accepts(child):
            jobs.append((Job(engine_fen(child), MAX_DEPTH), index))
        else:
            return None
    return root, jobs


@dataclass(frozen=True)
class Evidence:
    """What the scan and the engine found for one decision, before any averaging."""
    scan_attacked: np.ndarray  # (S,)   our king is attacked on this scanned state
    scan_suicide: np.ndarray   # (S, n) the move loses the king on this scanned state
    root_attacked: np.ndarray  # (R,)   the same two, for the states the engine scored in full
    root_suicide: np.ndarray   # (R, n)
    root_values: np.ndarray    # (R, n) value of each move there; LOSS where it loses the king
    sampled: int               # states sent to the engine
    depths: tuple[int, ...]    # search depth completed on each state that had legal moves
    scan_count: np.ndarray | None = None  # (S,) times each scanned state was drawn; None: once each
    root_count: np.ndarray | None = None  # (R,) the same for the scored states
    scan_hang: np.ndarray | None = None   # (S, n) the move hangs the piece it moves there; None: not looked at
    scan_ambush: np.ndarray | None = None  # (S, n) the move's ambush chance there; None: not looked at


def draw(states: Sequence[FowBoard], weights: Sequence[float] | None, rng: random.Random,
         every: bool = False) -> list[tuple[FowBoard, float]]:
    """The states to look at, each with the number of times it was drawn.

    Without weights (or with equal ones): every state once, in random order. With
    weights: SCAN_STATES draws in proportion to them, evenly spaced through the total so
    that a state's count is its fair share to within one; the states drawn most often
    come first. A state that holds a tenth of the weight is then looked at once and
    counted for a tenth of the draws, instead of being one voice among hundreds.

    A state with less than one draw's share of the weight can go without a draw and is
    then never looked at. With ``every``, a set of at most SCAN_STATES states is not
    drawn from at all: every state is returned, counted by its exact share of the draws,
    the heaviest first.
    """
    if (weights is None or len(weights) != len(states) or not states
            or max(weights) <= min(weights) * (1 + 1e-12)):
        return [(state, 1.0) for state in rng.sample(list(states), len(states))]
    order = rng.sample(range(len(states)), len(states))  # so that ties fall at random
    if every and len(states) <= SCAN_STATES:
        total = sum(max(weights[i], 0.0) for i in order)
        order.sort(key=lambda i: -weights[i])  # stable: equal weights stay in random order
        return [(states[i], SCAN_STATES * max(weights[i], 0.0) / total) for i in order]
    share = np.cumsum([max(weights[i], 0.0) for i in order])
    points = (rng.random() + np.arange(SCAN_STATES)) * share[-1] / SCAN_STATES
    counts = np.bincount(np.minimum(np.searchsorted(share, points, side="right"), len(order) - 1),
                         minlength=len(order))
    drawn = sorted(np.flatnonzero(counts), key=lambda j: -counts[j])  # stable: ties stay random
    return [(states[order[j]], float(counts[j])) for j in drawn]


def gather(pool: EnginePool, states: Sequence[FowBoard], our_moves: Sequence[chess.Move],
           side: chess.Color, deadline: float, rng: random.Random,
           weights: Sequence[float] | None = None, every: bool = False,
           hang: bool = False, ambush_ply: int | None = None) -> Evidence | None:
    """Scan sampled ``states`` for moves that lose the king and have Stockfish score as many
    as fit before ``deadline``. ``weights`` (one per state, optional) decide which states
    are sampled and how much each counts; ``every`` is passed on to ``draw``. With ``hang``
    the scan also notes the moves that hang the piece they move on each state (see ``hangs``),
    and with ``ambush_ply`` (the ply of the move we are choosing) each move's chance there
    of winning at once (see ``ambush_chance``). None when nothing usable came of it."""
    start = time.monotonic()
    n_moves = len(our_moves)
    if pool.ready_count() == 0 or deadline - start < MIN_ENGINE_SECONDS:
        return None

    # 1. On a wide sample, find the moves that lose the king at once.
    scanned: list[tuple[FowBoard, MoveClasses]] = []
    counts: list[float] = []
    scan_until = start + SCAN_SHARE * (deadline - start)
    for state, count in draw(states, weights, rng, every):
        now = time.monotonic()
        if len(scanned) >= SCAN_STATES or now > deadline or (scanned and now > scan_until):
            break
        classes = classify(state, our_moves) if state.turn == side else None
        if classes is not None:
            scanned.append((state, classes))
            counts.append(count)
    if not scanned:
        return None
    scan_suicide = np.zeros((len(scanned), n_moves), dtype=bool)
    for row, (_, classes) in enumerate(scanned):
        scan_suicide[row, list(classes.suicide)] = True
    scan_attacked = np.array([state.is_check() for state, _ in scanned])
    scan_count = np.array(counts)
    scan_hang = None
    if hang:
        scan_hang = np.array([[hangs(state, move) for move in our_moves] for state, _ in scanned])
    scan_ambush = None
    if ambush_ply is not None:
        scan_ambush = np.array([[0.0 if lost else ambush_chance(state, move, ambush_ply)
                                 for move, lost in zip(our_moves, scan_suicide[row])]
                                for row, (state, _) in enumerate(scanned)])

    # 2. Have Stockfish score the first of those states, as many as the time allows.
    engine_seconds = deadline - time.monotonic()
    if engine_seconds < MIN_ENGINE_SECONDS:
        return None
    max_jobs = max(1, int(engine_seconds * pool.ready_count() / MIN_SLICE))
    roots: list[_Root] = []
    rows: list[int] = []                # the scanned state each root is
    jobs: list[Job] = []
    owners: list[tuple[int, int]] = []  # (root, move index or -1) of each job
    for row, (state, classes) in enumerate(scanned):
        if len(roots) >= MAX_ROOTS or len(jobs) >= max_jobs:
            break
        prepared = _prepare_root(state, classes, our_moves)
        if prepared is None:
            continue
        root, root_jobs = prepared
        for job, index in root_jobs:
            jobs.append(job)
            owners.append((len(roots), index))
        roots.append(root)
        rows.append(row)
    if not roots:
        return None
    results = pool.run(jobs, deadline, MIN_SLICE, MAX_SLICE) if jobs else []

    # 3. One row of values per state; a state missing any value is left out.
    values = np.full((len(roots), n_moves), np.nan)
    usable = np.ones(len(roots), dtype=bool)
    depths: list[int] = []
    for r, root in enumerate(roots):
        values[r, list(root.classes.suicide)] = LOSS
        values[r, root.wins] = WIN  # castling that leaves the opponent no safe reply
    for (r, index), result in zip(owners, results, strict=True):
        if result is None:
            usable[r] = False
        elif index < 0:
            legal = roots[r].classes.legal
            ucis = [our_moves[i].uci() for i in legal]
            depth = result.complete_depth(ucis)
            if depth is None:
                usable[r] = False
            else:
                values[r, list(legal)] = [result.scores[uci][depth] for uci in ucis]
                depths.append(depth)
        else:
            reply = None if result.no_moves else result.best()  # the opponent's best there
            if reply is None:
                usable[r] = False
            else:
                values[r, index] = -reply
    usable &= ~np.isnan(values).any(axis=1)
    for r in np.flatnonzero(usable):
        _apply_fog_rules(roots[r], our_moves, values[r])
    use = np.flatnonzero(usable)
    kept = np.array(rows, dtype=int)[use]
    # A state where every move loses the king needs no engine, so it is "scored" even if
    # every engine failed. Alone, such states say nothing about which move to prefer.
    if len(use) == 0 or (scan_suicide[kept].all() and not scan_suicide.all()):
        return None
    return Evidence(scan_attacked, scan_suicide, scan_attacked[kept], scan_suicide[kept],
                    values[use], len(roots), tuple(depths), scan_count, scan_count[kept],
                    scan_hang, scan_ambush)


def _apply_fog_rules(root: _Root, our_moves: Sequence[chess.Move], values: np.ndarray) -> None:
    """Correct Stockfish's values on one state where this game's rules differ from chess."""
    state = root.state
    mate_in_one = mate_value(1)
    # Stalemate is a draw to Stockfish (exactly 0); here the side with no safe move must
    # still move and loses its king. Checkmate is the same thing, with one exception:
    # the king may castle out of check here. Where that saves it, what Stockfish calls
    # mate is only a check, and nothing it reported says what the move is worth.
    only_a_check = []
    for index in root.classes.legal:
        if values[index] == DRAW or values[index] == mate_in_one:
            state.push(our_moves[index])
            try:
                trapped = no_safe_reply(state)
            finally:
                state.pop()
            if trapped:
                root.wins.append(index)
            elif values[index] == mate_in_one:
                only_a_check.append(index)
    values[root.wins] = WIN
    if only_a_check:
        # Valued like the worst of the other moves there: never preferred to any of them
        # on the strength of a mate that is not one, and the state still speaks for the rest.
        others = [values[index] for index in root.classes.legal + root.classes.fow_only
                  if index not in only_a_check]
        values[only_a_check] = min(others, default=DRAW)
    # At 99 plies without progress a quiet move ends the game as a draw before the
    # opponent has to answer it, even a move that mates. Stockfish puts mate first.
    if state.halfmove_clock == 99:
        for index in root.classes.legal + root.classes.fow_only:
            if not state.is_zeroing(our_moves[index]):
                values[index] = DRAW


def ambush_share(evidence: Evidence, ambush: float,
                 attacked_weight: float = ATTACKED_WEIGHT) -> np.ndarray | None:
    """Each move's chance of winning at once: ``ambush`` times its average ambush chance
    over the scanned states in which our king survives the move, the states counted as
    ``weigh`` counts them. None when the switch is off or the scan did not look."""
    if ambush <= 0 or evidence.scan_ambush is None:
        return None
    weight = np.where(evidence.scan_attacked, attacked_weight, 1.0)
    if evidence.scan_count is not None:
        weight = weight * evidence.scan_count
    alive = weight[:, None] * ~evidence.scan_suicide  # (S, n)
    chance = (alive * evidence.scan_ambush).sum(axis=0) / np.maximum(alive.sum(axis=0), 1e-12)
    return np.clip(ambush * chance, 0.0, 1.0)


def weigh(evidence: Evidence, attacked_weight: float = ATTACKED_WEIGHT,
          suicide_weight: float = 1.0, blunder_weight: float = 1.0,
          blunder_drop: float = BLUNDER_DROP,
          hang_penalty: float = 0.0, ambush: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """(value, risk) of each move from the evidence.

    Every state counts as often as it was drawn (once each, unless the belief has
    weights), times ``attacked_weight`` if our king is attacked in it.
    ``risk`` is the weighted share of scanned states in which the move loses the king.
    The value is ``-risk + (1 - risk) * mean``, where ``mean`` is the move's weighted
    average Stockfish value over the scored states in which the king survives it. With a
    weight of 1, and the scanned states being the scored ones, that is the plain mean
    with -1 where the king is lost.

    ``suicide_weight`` above 1 makes a state in which a move loses the king count that
    many times in that move's risk, when our king is not attacked there already (an
    attacked state counts ``attacked_weight`` times for every move as it is).

    ``blunder_weight`` above 1 makes a scored state count that many times in a move's
    average when the move is a blunder there: the king survives it, but its value is
    ``blunder_drop`` or more below the best move's on that state. In lost local games
    the turning move was most often one that gave up a piece to a piece we could not
    see, and the capture that followed was possible in a tenth or more of the belief in
    74 of 120 such moves: the plain average accepted that chance.

    ``hang_penalty`` above 0 lowers a move's value by that much times the weighted share
    of scanned states in which the move hangs the piece it moves (see ``hangs``). It is
    a narrower rule than the blunder weight: it looks at one kind of mistake only, and
    at every scanned state instead of the scored ones alone. It needs the evidence to
    have been gathered with ``hang``.

    ``ambush`` above 0 credits a move with its chance of winning at once (see
    ``ambush_share``): where the king survives the move it is worth a win with that
    chance and its Stockfish average otherwise. The average assumes an opponent who sees
    everything, so it is what the move is worth when the ambush fails. The credit never
    lowers a value. It needs the evidence to have been gathered with ``ambush_ply``.
    """
    scan_weight = np.where(evidence.scan_attacked, attacked_weight, 1.0)
    root_weight = np.where(evidence.root_attacked, attacked_weight, 1.0)
    if evidence.scan_count is not None:
        scan_weight = scan_weight * evidence.scan_count
    if evidence.root_count is not None:
        root_weight = root_weight * evidence.root_count
    if suicide_weight == 1.0:
        risk = scan_weight @ evidence.scan_suicide / scan_weight.sum()
    else:
        extra = evidence.scan_suicide & ~evidence.scan_attacked[:, None]
        by_move = scan_weight[:, None] * np.where(extra, suicide_weight, 1.0)  # (S, n)
        risk = (by_move * evidence.scan_suicide).sum(axis=0) / by_move.sum(axis=0)
    safe = ~evidence.root_suicide
    if blunder_weight == 1.0:
        count = root_weight @ safe
        total = root_weight @ np.where(safe, evidence.root_values, 0.0)
    else:
        best = np.where(safe, evidence.root_values, -np.inf).max(axis=1)  # (R,)
        blunder = safe & (best[:, None] - evidence.root_values >= blunder_drop)
        by_move = root_weight[:, None] * np.where(blunder, blunder_weight, 1.0)  # (R, n)
        count = (by_move * safe).sum(axis=0)
        total = (by_move * np.where(safe, evidence.root_values, 0.0)).sum(axis=0)
    known = count > 0
    # A move that loses the king on every scored state, yet not on every scanned one, has
    # no value to go by. It gets the lowest value of the moves that do: not preferred to
    # any of them, but not written off as a certain loss either.
    unknown = float(np.min(total[known] / count[known])) if known.any() else LOSS
    when_safe = np.where(known, total / np.maximum(count, 1e-12), unknown)
    chance = ambush_share(evidence, ambush, attacked_weight)
    if chance is not None:
        when_safe = chance * WIN + (1.0 - chance) * when_safe
    value = -risk + (1.0 - risk) * when_safe
    if hang_penalty > 0 and evidence.scan_hang is not None:
        value = value - hang_penalty * (scan_weight @ evidence.scan_hang / scan_weight.sum())
    return value, risk


def stockfish_search(pool: EnginePool, states: Sequence[FowBoard],
                     our_moves: Sequence[chess.Move], side: chess.Color, budget: float,
                     rng: random.Random, repeat_counts: Sequence[int] | None = None,
                     weights: Sequence[float] | None = None,
                     every: bool = False, suicide_weight: float = 1.0,
                     blunder_weight: float = 1.0,
                     blunder_drop: float = BLUNDER_DROP,
                     hang_penalty: float = 0.0,
                     style: Sequence[float] | None = None,
                     ambush: float = 0.0, ply: int = 0) -> StockfishResult | None:
    """The move with the best value over sampled ``states``; see ``weigh`` for the value.

    ``weights`` is given when the belief has them (one per state) and None when its
    states all count alike. ``every``, ``suicide_weight``, ``blunder_weight`` (with
    ``blunder_drop``) and ``hang_penalty`` are switches that are off by default; see
    ``draw`` and ``weigh``. ``style``, also off by default, is one number per move (zero or
    below) that is added to its value before the choice: a learned preference that
    separates moves of nearly the same value (see ``fow.obscuro.style``). ``ambush``, off
    by default, credits a move with its chance of winning at once by an attack on the
    king that the opponent cannot see (see ``weigh``); ``ply`` is then the ply of the move
    being chosen (1 for White's first).

    None when it cannot say anything: no engine, no time, no state that fits our view, or
    no state the engine finished. The caller then falls back to the PCFR+ search.
    """
    evidence = gather(pool, states, our_moves, side, time.monotonic() + budget - RESERVE, rng,
                      weights, every, hang=hang_penalty > 0,
                      ambush_ply=ply if ambush > 0 else None)
    if evidence is None:
        return None
    value, risk = weigh(evidence, suicide_weight=suicide_weight,
                        blunder_weight=blunder_weight, blunder_drop=blunder_drop,
                        hang_penalty=hang_penalty, ambush=ambush)
    if style is not None:
        value = value + np.asarray(style, dtype=float)

    # Choose: exact ties at random, and not the same shuffle again when winning.
    ranked = value + 1e-9 * np.array([rng.random() for _ in our_moves])
    top = int(np.argmax(ranked))
    strategy = np.zeros(len(our_moves))
    strategy[top] = 1.0
    counts = None if repeat_counts is None else np.asarray(repeat_counts, dtype=float)
    chosen = choose_action(strategy, ranked, float(value[top]), counts)
    depths = evidence.depths
    chance = ambush_share(evidence, ambush)
    return StockfishResult(our_moves[chosen], float(value[chosen]), float(risk[chosen]),
                           len(evidence.scan_attacked), evidence.sampled,
                           len(evidence.root_attacked),
                           (min(depths), max(depths)) if depths else None, chosen != top,
                           tuple(float(v) for v in value), tuple(float(r) for r in risk),
                           0.0 if chance is None else float(chance[chosen]))
