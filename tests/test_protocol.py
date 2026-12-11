"""Play a full game against each bot process and check every stdout line."""
from __future__ import annotations

import os
import random
import re
import select
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import fow  # noqa: E402,F401
import chess  # noqa: E402
import referee  # noqa: E402

MOVE_LINE = re.compile(r"move [a-h][1-8][a-h][1-8][qrbn]?")
READ_TIMEOUT = 15.0


def read_line(proc: subprocess.Popen) -> str:
    ready, _, _ = select.select([proc.stdout], [], [], READ_TIMEOUT)
    assert ready, "bot produced no output within the timeout"
    line = proc.stdout.readline()
    assert line, "bot closed stdout"
    return line.rstrip("\n")


OBSCURO = ["--max-states", "300", "--move-time"]
STOCKFISH = os.environ.get("FOW_STOCKFISH", "")
FAKE_ENGINE = Path(__file__).with_name("fake_uci_engine.py")

# name -> (bot folder, arguments, engine faults or None, texts its stderr must contain;
#          a tuple of texts means any one of them)
CASES = {
    "random": ("random", [], None, []),
    "greedy": ("greedy", [], None, []),
    # The sparring partner: Stockfish on a last-seen guess of the board, in several styles.
    # The style is an argument here (FOW_STYLE sets it when run from the tournament tool).
    "sparring": ("sparring", [], "", ["sparring: style plain", "sparring: engine ready", "sparring[plain]: "]),
    "sparring hunter": ("sparring", ["--style", "hunter"], "",
                        ["sparring: style hunter", "sparring: engine ready", "sparring[hunter]: "]),
    "sparring, no engine built": ("sparring", ["--stockfish", "no/such/binary"], None,
                                  ["no engine at", "no engine"]),
    "obscuro": ("obscuro", [*OBSCURO, "0.05", "--stockfish", "off"], None,
                ["stockfish is switched off"]),
    "obscuro, no engine built": ("obscuro", [*OBSCURO, "0.05", "--stockfish", "no/such/binary"],
                                 None, ["no stockfish at"]),
    "obscuro with an engine": ("obscuro", [*OBSCURO, "0.3"], "",
                               ["stockfish ready: 2 of 2 engines", "obscuro: sf "]),
    # Each engine answers one position and exits; so does every replacement. Whether the
    # bot replaces them depends on how fast they started (it does not spend a restart it
    # cannot afford), so either ending is right: restarts used up, or none attempted.
    "obscuro, engines keep dying": ("obscuro", [*OBSCURO, "1.0"], "die_at=3",
                                    ["stockfish engine lost (exited",
                                     ("stockfish is gone for this game",
                                      "no stockfish result (0 engines running)"),
                                     "obscuro: PCFR+ search with the"]),
    "obscuro, engine never answers": ("obscuro", [*OBSCURO, "0.3"], "mute",
                                      ["stockfish did not start"]),
    "obscuro with stockfish": ("obscuro", [*OBSCURO, "0.3", "--stockfish", STOCKFISH], None,
                               ["stockfish ready: 2 of 2 engines", "obscuro: sf "]),
    # The set of positions kept by the compiled helper (HELPER is replaced by its path).
    "obscuro with the helper": ("obscuro", [*OBSCURO, "0.3", "--positions", "HELPER"], "",
                                ["position-set helper ready", "obscuro: sf "]),
    "obscuro with the helper, no engine": ("obscuro", [*OBSCURO, "0.05", "--stockfish", "off",
                                                       "--positions", "HELPER"], None,
                                           ["position-set helper ready", "stockfish is switched off"]),
    "obscuro, the helper stops answering": ("obscuro", [*OBSCURO, "0.05", "--stockfish", "off",
                                                        "--positions", "STUCK"], None,
                                            ["position-set helper ready", "position-set helper lost"]),
    "obscuro, no helper built": ("obscuro", [*OBSCURO, "0.05", "--stockfish", "off",
                                             "--positions", "no/such/binary"], None,
                                 ["no position-set helper at"]),
    # These are the uploaded versions kept as their own bots (see docs/versions.md). v3, v4
    # and v5 play through their own engine code, driven by the scripted engine.
    "obscuro_v2": ("obscuro_v2", [*OBSCURO, "0.05"], None, []),
    "obscuro_v3 with an engine": ("obscuro_v3", [*OBSCURO, "0.3"], "",
                                  ["stockfish ready: 2 of 2 engines", "obscuro: sf "]),
    "obscuro_v4 with an engine": ("obscuro_v4", [*OBSCURO, "0.3", "--positions", "off"], "",
                                  ["stockfish ready: 2 of 2 engines", "obscuro: sf "]),
    "obscuro_v5 with an engine": ("obscuro_v5", [*OBSCURO, "0.3", "--positions", "off"], "",
                                  ["stockfish ready: 2 of 2 engines", "obscuro: sf ",
                                   "belief net tau 0.3 mix 0.8"]),
    # The experimental bot: the growing tree (Obscuro's search), and its PCFR+ fallback.
    "eBotI with an engine": ("eBotI", [*OBSCURO, "0.4", "--positions", "off"], "",
                             ["stockfish ready: 2 of 2 engines", "obscuro: sf "]),
    "eBotI tree search": ("eBotI", [*OBSCURO, "0.4", "--positions", "off", "--search", "obscuro"], "",
                          ["stockfish ready: 2 of 2 engines", "obscuro: gt "]),
    "eBotI tree search in C++": ("eBotI", [*OBSCURO, "0.4", "--positions", "HELPER_EBOTI", "--search", "obscuro"], "",
                                 ["position-set helper ready", "obscuro: gt++ "]),
    "eBotI, no engine": ("eBotI", [*OBSCURO, "0.1", "--stockfish", "off", "--positions", "off"], None,
                         ["stockfish is switched off", "value="]),
}
# A stand-in for the helper that answers its first command and nothing after it.
STUCK_HELPER = """#!/bin/bash
echo "ok size=1 exact=1 weighted=0 ess=1.000 ep=0 parents=0 expanded=0 kids=0 ms=0.00"
exec sleep 600
"""


@pytest.mark.parametrize("case", sorted(CASES))
def test_full_game_stdout_is_protocol_only(case: str, tmp_path: Path, request) -> None:
    bot, args, faults, expected_log = CASES[case]
    if case == "obscuro with stockfish" and not Path(STOCKFISH).is_file():
        pytest.skip("FOW_STOCKFISH is not a Stockfish binary")
    env = dict(os.environ, PYTHON=sys.executable)
    env.pop("FOW_STOCKFISH", None)  # each case names its own engine
    env.pop("FOW_POSITIONS", None)  # and its own helper
    if "HELPER" in args:
        args = [request.getfixturevalue("helper") if arg == "HELPER" else arg for arg in args]
    if "HELPER_EBOTI" in args:
        args = [request.getfixturevalue("helper_ebotI") if arg == "HELPER_EBOTI" else arg for arg in args]
    if "STUCK" in args:
        stuck = tmp_path / "stuck"
        stuck.write_text(STUCK_HELPER)
        stuck.chmod(0o755)
        args = [str(stuck) if arg == "STUCK" else arg for arg in args]
    if faults is not None:  # a scripted engine, started through a wrapper the bot can execute
        wrapper = tmp_path / "fakefish"
        wrapper.write_text(f'#!/bin/bash\nexec "{sys.executable}" "{FAKE_ENGINE}"\n')
        wrapper.chmod(0o755)
        args = [*args, "--stockfish", str(wrapper)]
        env["FAKE_UCI"] = faults
    log_path = tmp_path / "stderr.txt"
    with open(log_path, "w") as log_file:
        proc = subprocess.Popen(["bash", str(ROOT / "bots" / bot / "run.sh"), "--seed", "7", *args],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log_file,
                                text=True, bufsize=1, env=env)
    stdout_lines: list[str] = []
    side = chess.WHITE
    rng = random.Random(1)
    try:
        proc.stdin.write("fow\nw 180 2\n")
        proc.stdin.flush()
        stdout_lines.append(read_line(proc))
        assert stdout_lines[-1] == "ready"

        board = referee.FowBoard()
        repetitions = Counter({referee.position_key(board): 1})
        while referee.outcome(board, repetitions) is None and len(board.move_stack) < 1000:
            proc.stdin.write(referee.observation(board, side) + "\n")
            proc.stdin.flush()
            if board.turn == side:
                proc.stdin.write("100.0\n")
                proc.stdin.flush()
                line = read_line(proc)
                stdout_lines.append(line)
                assert MOVE_LINE.fullmatch(line), f"bad stdout line: {line!r}"
                move = chess.Move.from_uci(line[5:])
                assert move in referee.fow_moves(board), f"illegal move {move}"
            else:
                move = rng.choice(list(referee.fow_moves(board)))
            board.push(move)
            repetitions[referee.position_key(board)] += 1
    finally:
        proc.stdin.close()
        proc.wait(timeout=5)
        extra = proc.stdout.read()
    stdout_lines.extend(extra.splitlines())
    assert len(stdout_lines) > 1, "no moves were played"
    bad = [l for l in stdout_lines if l != "ready" and not MOVE_LINE.fullmatch(l)]
    assert not bad, f"non-protocol stdout lines: {bad}"
    log_text = log_path.read_text()
    for text in expected_log:
        any_of = text if isinstance(text, tuple) else (text,)
        assert any(one in log_text for one in any_of), f"{text!r} missing from stderr:\n{log_text[-2000:]}"
    assert "Traceback" not in log_text, log_text[-3000:]
