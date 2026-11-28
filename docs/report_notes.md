# Material for the project report

Facts for the final report, gathered on 2026-11-28: what the rubric asks for, what was
done by whom on version 5, and every number with its uncertainty. The report itself is to
be written by the team in its own words (the rubric says so, and grades statements the
graders do not understand harshly), so this file is a source, not a draft. Everything in
it can be checked against `docs/obscuro.md`, `docs/versions.md`, `tools/belief/` and the
replays under `results/`.

## The rubric, point by point

| Rubric asks for | Where it stands |
| --- | --- |
| An extensive AI statement: exactly which parts AI did and which were done by people | The v5 part is listed below in full. The team must add the same for versions 2 to 4 and for the experiments in `results/big/` that were run outside the v5 sessions (`guard*`, `fog08`). |
| Writing the team understands word for word | `docs/obscuro.md` and this file were written by the AI. Use them as sources and rewrite; do not paste. Each statistical sentence below says what it rests on. |
| Each member's contribution (groups) | Not recorded anywhere in the repository; the git authors are Sammy Krem and Ernesto Gomez. The team must write this. |
| What was tried, why, how it worked, including what did not work | Sections "Ablations" and "What did not work" below; `docs/obscuro.md` sections "Tried and dropped" and "Not built". |
| Statistical claims as precise as possible | Section "Every number" below: counts, standard errors, 95% intervals, p-values. |
| How course topics inspired the strategy | Section "Course topics" below. |

## What the AI did and what people did on version 5

Version 5 (the belief net) was built in Claude Code sessions on 2026-11-24 and cleaned up
on 2026-11-28. In those sessions the AI did the following, each step proposed by the AI
and approved by Sammy Krem, who set the goal ("a meaningful improvement over v4, grounded
in the course material"), chose the direction when asked, reviewed the results at each
stage, ran the long switch experiments in `results/big/` on the same machine, and decides
on the upload.

AI-done, in order:

1. Read the course site and compared its content with what v4 already had; recommended a
   learned belief model (lecture 9, decision-time planning with a learned belief over
   hidden state) as the one course topic not yet in the bot.
2. Identified the team's arena account from the public API by matching games to local
   play, and found that every recent loss was a king capture by a hidden piece.
3. Wrote `tools/belief/fetch_all_teams.py` and downloaded 3,994 recent public replays of
   every team (true boards included); reused 7,940 older replays of one team already on
   disk.
4. Wrote `build_belief_dataset.py` (rows: a side's view memory when it was to move, and
   the opponent's piece on every square), `train_belief.py` (PyTorch, residual tower,
   cross-entropy on hidden squares, games split not rows), `export_belief.py` (batch norm
   folded, NumPy arrays) and `verify_belief.py` (NumPy against PyTorch to 1e-5; the bot's
   `ViewMemory` planes against the dataset's).
5. Trained two nets: one on the 7,940 one-team games (overfit after epoch 4, held-out
   cross-entropy 0.36 per hidden square but weaker offline), one on all 11,934 games
   (6 epochs, best at epoch 5, held-out 0.356 per hidden square, 70% of hidden pieces on
   their exact square). The second is `bots/obscuro/belief_net.npz`.
6. Integrated it: `fow/obscuro/prior.py` (NumPy forward pass, 2 ms), the `prior` command
   in the C++ helper `positions.cpp` (score every possible position, per-turn factor kept
   apart from carried weights, report-only mode), `Belief.apply_prior` in Python with the
   same semantics, the flags `--prior-tau`, `--prior-mode`, `--prior-mix` in `bot.py`.
7. Wrote `eval_prior.py`/`read_eval.py`: replays our side of games through the real
   belief machinery and compares weightings against the true board (probability of the
   true position, log-score, effective sample size, calibration of "our king is attacked").
8. Found a bug while verifying: piece counts went negative when a promoted piece was
   captured; clipped at zero in `style.py`.
9. Ran the first 120-game match against frozen v4 (lost, 41.3%), diagnosed the cause
   from the bots' stderr (effective sample size collapsed) and from replaying the lost
   games offline, added the floor on the net's factor, and ran two more 120-game matches.
10. Wrote the tests (`tests/test_prior.py`), the documentation sections, and this file.

Human-done: the goal and its constraints; the choice to build the net when offered
alternatives; the choice to upload; the 1,000-game switch experiments (`plain`,
`capture`, `hang4`, `ambush10`) and the `guard*`/`fog08` experiments in `results/big/`;
all of versions 2 to 4 insofar as not stated otherwise in the team's own records (the AI
sessions that built v5 did not write v2 to v4; 3 of the 38 commits in this checkout carry
an AI co-author line, the rest carry none, which says nothing either way).

## Every number

All matches: local tournament (`tools/tournament.py`), 36 s + 0.4 s per game, the two bots
alternating colours, half the games with each listing order, frozen v4 (`bots/v4_a`) as
the opponent. Score counts a draw as half. The standard error treats each game's score
(1, 0.5, 0) as an independent draw; the interval is score +/- 1.96 standard errors; the
p-value is two-sided against a true score of 50%. Elo is 400 log10(s / (1 - s)).

| Match | Record | Score | 95% interval | p | Elo (95%) |
| --- | --- | --- | --- | --- | --- |
| v5, tau 0.3, no floor | 48-3-69 (n = 120) | 41.3% | 32.6% to 49.9% | 0.049 | -61 (-127 to 0) |
| v5, tau 0.3, floor 0.8, run 1 | 60-9-51 (n = 120) | 53.8% | 45.2% to 62.3% | 0.39 | +26 (-34 to +87) |
| v5, tau 0.3, floor 0.8, run 2 | 64-4-52 (n = 120) | 55.0% | 46.2% to 63.8% | 0.26 | +35 (-26 to +98) |
| runs 1 and 2 pooled | 124-13-103 (n = 240) | 54.4% | 48.2% to 60.5% | 0.16 | +30 (-12 to +74) |
| its four listing orders | 30-4-26, 30-5-25, 31-4-25, 33-0-27 | 53.3% to 55.0% | each about +/- 12 points | | |

Read this as: the floor's effect is established (41.3% to 54.4% is a 13-point swing, about
2.4 standard errors of the difference); the gain over v4 itself is likely but not shown at
the 5% level on 240 games. Halving the interval needs four times the games.

Baselines from the same harness (`results/big/tally.py`, 1,000 games each, the working bot
with v4's code against v4, i.e. a bot against itself): 494-42-464, 51.5%, interval 48.5%
to 54.5%. So the harness has about a 1.5-point lean toward the working bot on a self-match
and v5's 54.4% should be read against that, not against 50%. White scored 54.7% and Black
48.3% in that self-match: the first move is worth about 6 points at this time control.

Arena: v4 has 1185-64-975 over 2,224 games as the active version (54.7%, interval 52.7% to
56.8%, rating about 1830, rank 19 of 50 on 2026-11-25). The top is Greek Gift at about
2220, Knight Vision 2130, Farsight 2095. v5 was not uploaded as of 2026-11-28.

Offline belief quality (`eval_prior.py`), our side of games replayed through the real
machinery with the full exact set, the true position in the set in 97% to 99.6% of the
decisions. "Tail" is the share of decisions in which our king really was attacked but the
weighting put less than a fifth of the mass on positions where it is attacked (the loss
mode). ESS is the effective sample size as a fraction of the set, median over decisions
with at least 100 positions.

| Weighting | Arena, 30 games, 946 decisions: mean P(true) / log P / tail | Local v5-vs-v4, 120 games, 4,665 decisions: mean P(true) / log P / tail / ESS |
| --- | --- | --- |
| Equal odds | 0.133 / -4.65 / 27% | 0.141 / -4.64 / 27.5% / 1.00 |
| Opponent model (v4) | 0.191 / -4.11 / 13.5% | 0.266 / -3.10 / 9.4% / 0.050 |
| Net alone, tau 0.3 | 0.177 / -4.02 / 18.9% | 0.179 / -4.22 / 27.5% / 0.29 |
| Model x net, tau 0.15 | 0.216 / -3.86 / 13.5% | 0.286 / -3.03 / 12.7% / 0.035 |
| Model x net, tau 0.3 (match 1) | 0.233 / -3.89 / 10.8% | 0.297 / -3.14 / 13.9% / 0.022 |
| Model x net, tau 0.5 | 0.245 / -4.19 / 13.5% | 0.302 / -3.49 / 14.8% / 0.013 |
| Model x net, tau 0.3, floor 0.8 (v5) | 0.211 / -3.93 / 13.5% | 0.285 / -3.03 / 11.5% / 0.041 |

Training: 11,934 games, both sides of each, one row per decision of the observing side;
5% of games held out; held-out cross-entropy 0.356 per hidden square (equal odds over the
7 classes would be ln 7 = 1.95); 476k parameters; six epochs on an Apple GPU in PyTorch
2.15. The exact row counts are in the training run's `settings.json`.

## Ablations and what did not work

- Net alone against net on top of the model (table above): alone it only matches v4's
  model; the product is better than either. So the Stockfish model stays.
- Temperature tau (table above): 0.15 to 0.3 is the gain region; 0.5 and above are
  overconfident (log-score falls while mean P(true) still rises, i.e. it is right more
  often but wrong by more).
- The floor (match 1 against runs 1 and 2, and the ESS column): without it the weights
  sharpen so much that the search samples few distinct positions (median ESS 66 against
  v4's 769 when the set has 10,000 or more positions; 8 against 20 at 100 to 1,000) and
  the king-attack tail worsens from 9.4% to 13.9%; with it ESS returns to 0.041 against
  0.050 and the tail to 11.5%.
- The net did not move the tail on arena games (13.5% with and without it): the gain is in
  the ordinary decisions, not in the rare ambush, which is still the loss mode.
- 1,000-game switch experiments by the team (`results/big/tally.py`), all against v4:
  capture bonus 0.05 at 50.9%, hang penalty 4 at 50.3%, ambush credit 1 at 48.9%, none
  distinguishable from the 51.5% self-match. `guard1`/`guard2` (loose-piece penalty with
  hang penalty) at 39.6% and 42.9% over 500 games, clearly worse. `fog08` (a value net
  from a separate repository) at 47.1% over 240 games.
- Earlier, dropped (`docs/obscuro.md`, "Tried and dropped"): a lower risk factor for
  attacked positions, a margin on the king-loss risk, flattening or half-mixing the
  weights in the search, counting observation-move pairs against repetition.

## Course topics

- Regret matching and CFR: the fallback search solves a depth-2 subgame over the position
  set with PCFR+ (predictive regret matching plus), the course's main equilibrium method.
  It is what v2 played and what v3 to v5 play when Stockfish is unavailable.
- Decision-time planning with a belief over hidden state (lecture 9): v3 to v5 sample
  positions from the belief and search each with Stockfish, averaging the values; the
  belief net makes that belief learned rather than hand-built, the Ataraxos idea in
  miniature (train on data where the hidden state is known, then plan against the learned
  belief).
- Opponent modelling: v4's weights are a one-ply softmax model of the opponent's move
  choice (temperature 0.06, 80/20 mixed with uniform), the course's "model the opponent
  as a noisy optimiser" view; the net corrects it with the population's actual habits.
- Overconfidence of independent marginals and tempering: the net's per-square odds are
  summed as if independent, so the raw product is too sharp; the temperature and the floor
  are the fix, and the effective sample size is the diagnostic that showed why the
  untempered version lost.
- Evaluation practice: frozen versions, matched listing orders, self-match baselines,
  intervals on every score, and offline measurement against ground truth before spending
  games on a match.
