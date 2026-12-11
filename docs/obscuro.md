# Obscuro

A reduced version of Obscuro ([Zhang and Sandholm, arXiv:2506.01242](https://arxiv.org/abs/2506.01242)).
The bot is `bots/obscuro/`; the algorithm is the `fow/obscuro/` package. The team doc
"Obscuro: the search pipeline, formally" has the full derivation.

The bot keeps a belief set and has two ways to pick a move from it. With a Stockfish binary
it uses the [Stockfish search](#stockfish-search); without one, or whenever that search
cannot answer, it uses the PCFR+ search described first. Its first stderr lines say which.

## One move (PCFR+ search)

1. **Belief** (`positions.cpp`, `position_set.py`; `belief.py`). Keep P, every position
   consistent with our observations, filtered exactly after each ply. A compiled helper
   keeps it in full, up to 200,000 states (see [The position set](#the-position-set));
   without the helper Python keeps it, capped at 1,500. With Stockfish running, each
   state also has a weight: how likely the opponent's unseen moves that lead to it are
   (see [Weighted belief](#weighted-belief)).
2. **Subgame** (`subgame.py`). Sample up to 200 roots from P and build a depth-2 game:
   chance picks a root, we move (one infoset, since every root looks the same to us),
   the opponent replies (infosets keyed by what it sees), leaves are scored by the heuristic.
3. **Solve** (`regret.py`, `solver.py`). Alternating PCFR+ on that game.
4. **Move** (`search.py`). Play the top action of the last iterate.

## Stockfish search

Step 1 is the same. Steps 2 to 4 are replaced (`stockfish_search.py`, `engine.py`):

2. **Scan.** Draw 256 states from P in proportion to their weights; a state drawn several
   times is looked at once and counts that many times. (Without weights: every state once,
   in random order, up to 256.) On each, split our moves into orthodox-legal moves, moves
   that leave our king capturable there (an immediate loss), and castling out of or through
   attack (legal only in Fog of War).
3. **Score.** Two Stockfish processes search up to 64 of those states, the ones drawn most
   often first, with MultiPV, which
   gives every orthodox-legal move a value on each state: `tanh(centipawns / 600)`, the
   paper's scale, plus a small term that keeps rising so that the larger of two winning
   scores still counts for more. They share the move's time equally and report the deepest
   iteration they finished, typically depth 5 to 8. A Fog-of-War-only castling move is
   scored from the position after it.
4. **Move.** For each move, `value = -risk + (1 - risk) * mean`, where `risk` is the share
   of scanned states in which it loses the king and `mean` is its average Stockfish value
   over the states where it does not. In both, a state in which our king is attacked counts
   six times (see below). Play the best, with the same repetition rule as below.

Why this is a fair swap: in the depth-2 game two belief states never look alike to the
opponent, because it always sees its own pieces. So the PCFR+ search already treats the
opponent as knowing which position is the real one. The only thing it keeps from the
opponent is a move of ours that the opponent cannot see. Stockfish shows it that move as
well and otherwise does the same, only deeper and with a real evaluation. What neither
search has is the paper's reasoning about what the opponent does not know about where
*our* pieces stood before that move (KLUSS roots).

Why attacked states count six times: an opponent who can attack our king out of sight
usually does, more often than P allows for. Replaying 28 games (1,053
decisions) against the true boards, the plain share underestimated the chance of losing the
king two to four times over; when 1 to 5% of the states had our king attacked, it really was
attacked 15 to 25% of the time. A weight of 6 on those states makes the predicted number of
lost kings match the actual number. When no state has the king attacked, it never was: none
of the 31,389 moves given zero risk lost the king. On 34 later games (1,965 decisions) that
had no part in choosing it, a weight near 4.5 matches the count, and between 1 and 12 the
quality of the chosen moves changes by a few percent at most, so the 6 was kept. (Those
replays were made without weights. With a weighted belief the share is closer to the
truth and a factor of 2 would match the count; the 6 stays, for the reason given at the
end of [Weighted belief](#weighted-belief).)

What Stockfish is not trusted with:

- **Positions it cannot take.** Stockfish 19 exits on a position it considers impossible,
  for example one where the side to move can capture the king. `engine_accepts` mirrors its
  checks and such states are skipped. Positions reached by play always pass, and a belief
  repair keeps the opponent's material possible, so that its states pass as well. A test
  sends several hundred of each kind to the real engine.
- **Fog of War rules.** King safety is decided by our own code, not by the engine. A move
  after which the opponent has no safe reply is a win. Stockfish calls that a draw when it
  is stalemate (here the stalemated side must move and lose its king), so every move it
  scores as exactly 0 is checked. A move it calls mate in one is checked too: here the king
  may castle out of check, and where that saves it the move is worth, on that state, no
  more than the worst of the other moves. At 99 plies
  without a capture or pawn move, any other move is scored as the draw the referee declares
  before the opponent has to answer. A state whose count is 100 or more cannot have the
  real one (the opponent moved a pawn out of our sight at some point); it is sent with a
  count too low to matter.
- **Staying alive.** Every wait on an engine has a deadline. An engine that exits or stops
  answering is killed, its states are left out of the average, and the log says why; output
  that is not a search line is ignored. Dead engines are replaced up to three times per
  game. That runs on our clock, so it is only tried when half of what the move has left
  (3 s at most) is at least one and a half times what an engine needed to start. Engines
  that did not come up before the game are tried again on the first moves in the same
  way. If no state gets scored, the PCFR+ search runs with what is left of the move's
  time; if that is under 0.1 s the fallback move is played. The log says which.
- **Reports after "stop".** A search stopped mid-iteration prints a last report that mixes
  depths and can contain placeholder scores. Only completed iterations are used.

### Weighted belief

P says which positions are possible, not which are likely. Counting them all alike amounts
to assuming that the opponent plays its unseen moves at random. In one arena game the bot
recaptured on d4 with a knight and lost it to the queen: the opponent had retreated the
queen to d8 and brought a knight to c6, two natural moves, but in P each was one move
among thirty.

So each state has a weight (`belief.py`, `opponent.py`):

- **Where it comes from.** After each opponent move, Stockfish scores every move the
  opponent had, one ply deep, in each state that was possible before it. A softmax turns
  the scores into odds (temperature 0.06 on the value scale, about a third of a pawn),
  mixed 80/20 with equal odds so that no move is ruled out. A state's weight is its
  parent's weight times the odds of the move, added up over all the ways to reach it; a
  test compares the result with a count over every sequence of unseen moves. A state in
  which the opponent could have taken our king, and did not, keeps 2% of its weight.
- **What it models.** Good play, not any particular opponent, and it judges the moves as
  if the opponent saw the whole board. This is our addition. Obscuro has no model of the
  opponent and draws the positions it adds from P at random, all alike. Where it does
  weight the opponent's possible positions, in its Resolve step, the weights come from
  the opponent strategy its previous search computed, mixed half and half with equal
  odds (appendix C.3). Weighting P by a model of the opponent's play is something the
  paper leaves as future work.
- **Where it is used.** The search draws its states by weight (above). When the set has to
  be cut to the cap, the heaviest three quarters of the cap are kept and the rest is drawn
  at random from the other states, each drawn state's weight scaled up to stand for the
  ones not drawn, so that unlikely states keep their share. States a top-up adds
  (`replenish`) are grown from likely states and get a quarter of the weight between them.
- **What it costs.** A third of a millisecond per state on the development machine, and
  per move at most 0.5 s and 15% of the move's time; states the engines did not get to (the
  lightest) use equal odds. With the belief kept in Python it is timed as part of the
  belief update, so the cap that follows the clock makes room for it; with the compiled
  helper only the helper's own work is timed, and those two limits are what bound it.

Measured by replaying our side of 100 public arena games (2,675 decisions) against the
true boards, with a Python belief capped at 800 states, without weights and with them.
Each decision is searched for half a second from both beliefs; the engines' memory is
cleared before every search and the order alternates, so that neither profits from what
the other has just searched. (An earlier comparison did not do that and flattered whichever
was searched second.)

| | Without weights | With weights |
| --- | --- | --- |
| True position is in the belief | 42% | 63% |
| Probability the belief gives it (mean) | 2.7% | 6.0% |
| Value lost by the chosen move (mean, true board, Stockfish depth 10) | 0.048 | 0.041 |
| ... against teams rated 1600 and up (46 games) | 0.050 | 0.040 |
| ... against the others (54 games) | 0.045 | 0.043 |
| Chosen moves that lose more than 0.3 | 83 | 62 |
| Chosen moves that lose the king | 50 | 47 |

The difference in the third row is two and a half standard errors, counting each game as
one observation; the total was better in 62 games and worse in 34 (against the stronger
teams, 37 and 9). Against the weaker teams there is no difference to speak of, in either
direction. Mixing the weights half and half with equal odds in the search, or flattening
them, was no better.

What the weights do not fix: they judge the opponent's moves as ordinary chess would. A
check from a square we cannot see is a poor move there if it can be blocked, so it gets a
low weight; here it is a strong move, because we may not answer it. That is why the
number of kings lost hardly changes, and why states with our king attacked still count
six times: with a factor of 2 the weighted search twice lost its king, in eight local
games as White against the previous version, to a queen check on the e-file that the
weights put at 2%. Obscuro has no such rule and needs none: its search over the whole
set of positions finds for itself that a hidden check is strong (see [Next](#next)).

In a move line, `ess=57` after `|P|=...` is the effective number of states: the size of
the set when all weigh the same, about 1 when one state has nearly all the weight. At the
end, `policy=412/650` says that Stockfish was asked about 650 states after the opponent's
last move and answered for 412 in the time it had; the others used equal odds.
`--equal-odds` switches the weights off. The temperature, the mix and the time limits are
at the top of `opponent.py`; the shares used when cutting and topping up at the top of
`belief.py`.

### The belief net

The weights above judge the opponent's moves as ordinary chess would. A second source of
weights was learned from the arena itself (`prior.py`; the switch is `--prior-tau`, 0.3 by
default, 0 turns it off): a small network, given what we see, says for every square we cannot see how
likely each of the opponent's pieces is to stand there. It was trained on public replays,
which carry the true boards, with the cross-entropy on the hidden squares as the loss
(`tools/belief/`, which also has the scripts). Its input is the one the style network
takes (`ViewMemory` in `style.py`: the last three views, the opponent's pieces last seen
on squares now hidden and for how long, the move number, its piece counts), so the two
share that code; the net is the same residual tower with a 7-way head per square, run with
NumPy in about 2 ms.

A position's score is the sum of the net's log odds over the squares hidden from us, and
its factor is (1 - mix) + mix * exp(tau * (score - best score)), where `--prior-mix` (0.8 by
default) is how far the net may go: with mix 0.8 no position loses more than 5 to 1 against
the one the net likes best, a guard for the positions the net is confidently wrong about.
With `--prior-mode multiply` (the default) the factor multiplies the weight the opponent
model gives, for this turn only: the helper keeps it apart from the weights it carries from
one set of positions to the next, so the factor is never counted twice (the `prior` command
in `positions.cpp`, `Belief.apply_prior` in Python). With `--prior-mode replace` the net's
weights stand on their own and the opponent model is not asked, which saves its engine time.
The exact set is untouched either way: the net only says which of the possible positions
are likely. Where the set is cut to the cap, the heaviest positions by the combined weight
are kept.

Measured by replaying our side of 30 arena games (946 decisions, the full set, the true
position in it in 937) and reading off the probability each weighting gives the true
position. The net was trained on 11,934 games (both sides of each): 3,994 recent games
of every team and 7,940 older games of one team; held-out cross-entropy 0.356 per hidden
square, 70% of hidden pieces on their square.

| Weighting | Mean P(true) | Median | Mean log P(true) |
| --- | --- | --- | --- |
| Equal odds | 0.133 | 0.0095 | -4.69 |
| Opponent model (v4) | 0.192 | 0.028 | -4.11 |
| Net alone, tau 0.3 | 0.178 | 0.026 | -4.05 |
| Opponent model times net, tau 0.15 | 0.218 | 0.040 | -3.86 |
| Opponent model times net, tau 0.3 | 0.236 | 0.039 | -3.89 |
| Opponent model times net, tau 0.5 | 0.249 | 0.029 | -4.19 |

So the net alone is about as good as the opponent model, and on top of it, at a low
temperature, it is clearly better by every measure. Higher temperatures are
overconfident: the net's odds for different squares are taken as independent, which they
are not, so a sum over 30 hidden squares overstates what it knows; tau 0.15 to 0.3 is
where the gain sits. The gain is in the positions' weights more than in the king: of the
37 decisions in which our king really was attacked, the weight such positions got rose
from 0.79 to 0.80 on average, and the share of those decisions where it was under a fifth
is 14% with and without the net.

Better weights did not win games, though. In a 120-game match at 36+0.4 against v4
(`bots/v4_a`, both listing orders) the bot with the net at tau 0.3, multiplied in, scored
48-3-69, 41%. Its stderr says why: the net's factor sharpens the weights so much that the
effective sample size collapses (median 66 against v4's 769 with 10,000 or more positions
in the set, 8 against 20 with 100 to 1,000), so the search sees far fewer of the possible
positions. Replaying those 120 games through the evaluator (4,665 decisions, with
`FOW_EVAL_TEAM=run.sh` to pick our side of a local replay) shows the same thing from the
other side: against v4's play the opponent model alone is already good (mean P(true)
0.266, log P -3.10, 9.4% of the really-attacked decisions with under a fifth of the weight
on attacked positions), and the net at tau 0.3 raises the mean to 0.297 but lowers the
log-score to -3.14, halves the effective sample size and raises that tail to 13.9%. The
floor is the answer to that: with mix 0.8 the log-score is -3.03, the effective sample
size 0.041 of the set against 0.050 without the net, the tail 11.5%; on the arena games
it keeps most of the gain (0.211 / -3.93 against 0.191 / -4.11) and leaves the tail where
it was. In the match, tau 0.3 with mix 0.8 scored 60-9-51 against v4 over 120 games
(53.8%, with 30-4-26 and 30-5-25 in the two listing orders), a swing of 13 points from
the floorless run, and 64-4-52 (55.0%; 31-4-25 and 33-0-27) in a second run of the same
setting. Over the 240 games that is 124-13-103, 54.4%, with the net ahead in all four
listing orders. The standard error is 3.1 points, so the 95% interval is 48.2% to 60.5%,
or about +30 Elo with an interval of -12 to +74; against the hypothesis of no difference
the two-sided p-value is 0.16. The floorless run's 41.3% has an interval of 32.6% to 49.9%
(p = 0.049). So the floor's effect is established, the gain over v4 is likely but not
proven at this sample, and a further 240 games would be needed to halve the interval.
Both runs shared the machine with another four-worker match (load average 50 to 90),
which slows both sides alike. tau 0.3, multiply, mix 0.8 is the default.

### The position set

Obscuro keeps every position consistent with what it has seen. In Python the update costs
about a millisecond a position here and four to five times that in the arena, so
`belief.Belief` holds a few hundred and has to sample, and the true position is then often
not among them. `positions.cpp` is the same update in C++, a few microseconds a position:
25,000 positions in 60 ms here. It runs as a helper process, like the engines, and keeps
the set up to 200,000 states; a larger one is cut down as before (the likeliest states
first).

- **The rules are the referee's.** The helper generates python-chess's pseudo-legal moves,
  castles without any attack test, and sees for a side its own squares and every square
  one of its pieces could move to. The tests compare it with the referee on 2,000 positions
  (the moves in order, what each side sees, the position after every move; 5.5 million such
  checks were run once, without a difference) and with `Belief` on whole games: after
  every ply the two hold the same positions with the same weights. `positions selftest`
  repeats a small part wherever it is built, and `build.sh` keeps the binary only if that
  passes.
- **What Python sees.** `position_set.PositionSet` has `Belief`'s interface. Its `states`
  are the whole set while it has at most 256 states, and otherwise 256 draws by weight
  (each state once, with its number of draws as its weight): what the search would have
  drawn itself. `len()` is the size of the full set, and that is the `|P|` in the log.
- **The policy** is asked about the 512 heaviest states (it costs Python a quarter of a
  millisecond a state); the others get equal odds, as they did when its time ran out.
- **What `Belief` still does**, on what Python has of the set: rebuilding a set that an
  observation has emptied and topping up a thin one. Both can only happen after the cap
  has cut the set, which is rare now.
- **If the helper is lost** (no answer in time, or it exits), the game goes on with a
  `Belief` started from what Python last saw, and the log says so once. If it was never
  built, or does not start, the bot says so and uses `Belief` from the first move.

The same replay as above, with a third belief: the full set, weighted by the same policy.

| | No weights, Python | Weights, Python (800) | Weights, full set |
| --- | --- | --- | --- |
| True position is in the set | 42% | 63% | 93% |
| Probability the set gives it (mean) | 2.7% | 6.0% | 8.3% |
| Value lost by the chosen move (mean) | 0.048 | 0.041 | 0.038 |
| Chosen moves that lose more than 0.3 | 83 | 62 | 51 |
| Chosen moves that lose the king | 50 | 47 | 46 |
| Time to update, per move, on this machine | 0.30 s | 0.39 s | 0.21 s |

Against the capped belief with weights the full set's gain in value is two standard errors
(better in 51 games, worse in 41); against no weights, nearly five. It does not lose fewer
kings. Half of those are lost in the 15% of decisions where even 200,000 states are not
the whole set, and in the others the true position is there but its weight is small: the
weights still judge a hidden attack as ordinary chess would. That is the search's part
(see [Next](#next)). The update is also the cheapest of the three, and in the arena, where
Python is slower and C++ is not, by a much wider margin.

### Setting it up

The Stockfish source is not in the repository. Fetch it once (about 100 MB, gitignored):

```sh
bash bots/obscuro/fetch_stockfish.sh     # Stockfish 19 and its network, checksum verified
```

Locally, build a copy for your machine anywhere outside `bots/` and point the bot at it
with a full path (`run.sh` changes directory, so a relative one is not found):

```sh
rm -rf /tmp/sf && cp -R bots/obscuro/stockfish /tmp/sf
make -C /tmp/sf/src -j build ARCH=apple-silicon COMP=clang \
    EXTRACXXFLAGS=-DNNUE_EMBEDDING_OFF                 # Linux: ARCH=x86-64-avx2 COMP=gcc
export FOW_STOCKFISH=/tmp/sf/src/stockfish             # 'off' plays without Stockfish
uv run pytest -rs                                      # -rs lists what was skipped, and why
```

On a Mac whose linker cannot find the SDK (`ld: ... tapi` errors), run
`export SDKROOT=/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk` first; the same goes
for rehearsing `build.sh`. Without `FOW_STOCKFISH` the tests that need the real engine are
skipped.

The position-set helper is one file with nothing to fetch. The tests build it themselves
(and are skipped where there is no C++ compiler). To play with it locally:

```sh
c++ -O2 -std=c++17 -o /tmp/positions bots/obscuro/positions.cpp
export FOW_POSITIONS=/tmp/positions                    # 'off' keeps the set in Python
```

For local games between two bots that both use Stockfish, give each bot its own folder
with a copy of the binary and of `nn-*.nnue` beside it (a hard link to the network file is
enough), and point each bot at its own with `--stockfish` in a small `run.sh` of its own;
`FOW_STOCKFISH` is one variable and would give both the same file. Engines started from
the same binary file share the network in memory, and a paused bot's engines then hold up
the other bot's engine start by about a second each, which can leave it with fewer.

The versions that were uploaded to the arena are kept as bots of their own, each with its
own build. `docs/versions.md` lists them and says how to play them against the working
bot. Leave `FOW_STOCKFISH` unset for those games.

In the arena, `bots/obscuro/build.sh` compiles the source that travels in the ZIP
(`uv run tools/package.py obscuro` copies the whole bot folder, about 80 MB zipped). It
logs the sandbox's CPU flags, compiles with plain `g++`, three files at a time, and then
starts the binary through the bot's own engine code and has it score the starting position
(a check that fails is repeated once). A binary that exits there (as one would on a CPU
without AVX2) or a build that does not compile is reported as not built. No step runs past
the 5-minute limit.

Before Stockfish, `build.sh` compiles `positions.cpp` (a few seconds) and runs its
self-test; the binary is kept only if that passes.

The script exits 0 whatever happens, because without Stockfish the bot still plays, on the
PCFR+ search, and without the helper it keeps its set in Python. A version like that would
be accepted, and its results would say nothing about either. To have it rejected instead,
create empty files `bots/obscuro/REQUIRE_STOCKFISH` and `bots/obscuro/REQUIRE_POSITIONS`
before packaging: the build then fails unless both engines start and search, and unless
the helper was built, and its log says near the top which of the files are present. Or
upload with "Activate automatically" unchecked and activate after reading the log.

After an upload, check three things:

- The build log has a line `build: POSITION SET OK: g++, ...s; selftest ok: ...`
  (`build: POSITION SET NOT BUILT: ...` gives the reason), and a game's stderr begins with
  `obscuro: position-set helper ready in ...s`.
- The build log ends with `build: STOCKFISH OK: ...; 2 of 2 engines ready in ...s, 20 of 20
  opening moves scored to depth ...`. `build: STOCKFISH NOT BUILT: ...` gives the reason.
- In a game's private stderr the move lines read `obscuro: sf ... eng=2 ...`. Lines without
  `sf` are PCFR+ moves, and `eng=1` means an engine was lost. The second line of the log is
  `obscuro: stockfish ready: 2 of 2 engines in ...s, binary <path>`, but the arena keeps
  only the last 16 KiB (a little over 100 of our moves), so in a long game go by the move
  lines.

In a move line, `|P|=1500~` is the size of the belief (`~`: it is a sample), and
`|P|=600~/600` means the clock has lowered the cap to 600 (see Time below).
`belief_update` is what updating it cost this turn.

To rehearse the build, package the bot, unzip `dist/obscuro.zip` somewhere outside the
repository and run `bash build.sh` there, then a game with that folder's `run.sh` and with
`FOW_STOCKFISH` unset (`env -u FOW_STOCKFISH ...`), so that the game uses the binary just
built: the ready line names it. On a Mac the script compiles with clang instead; the g++
recipe runs only on Linux (the tests run that branch with stand-ins for the tools, which
shows the script's logic but not whether g++ accepts the flags).

`MAX_ROOTS`, `SCAN_STATES`, `MAX_DEPTH` and the time slices are at the top of
`stockfish_search.py`; `--engines` sets the number of Stockfish processes (default 2, one
per physical core in the arena).

## Differences from the paper

| | Paper | This bot |
| --- | --- | --- |
| Belief | Exact P, up to 10^6 states | Exact up to 200,000 states (compiled helper; fewer when the clock is short), then the likeliest states first; once sampled, topped up towards 128 states where the fog allows. Without the helper, capped at 1,500 |
| Root weights | Positions added from P are drawn at random, all alike. Resolve's root distribution comes from the opponent strategy of the previous search, mixed half and half with equal odds | From Stockfish's one-ply scores of the opponent's moves, mixed 80/20 with equal odds (PCFR+ search: none) |
| Roots | KLUSS: our infoset plus histories the opponent confuses with it | Drawn from P each turn. Stockfish search: by weight, and states with our king attacked count six times. PCFR+ search: all alike |
| Opponent infosets | Full observation history | PCFR+ search: current observation and legal replies. Stockfish search: the opponent knows the position |
| Subgame safety | Resolve / Maxmargin gadget, tree reused across turns | None; tree rebuilt every turn |
| Tree | Grown by one-sided GT-CFR | PCFR+ search: fixed depth 2. Stockfish search: alpha-beta on each root, to depth 12 at most |
| Leaf eval | Stockfish 14, depth 1, inside the tree | PCFR+ search: material + squares occupied or attacked. Stockfish search: Stockfish 19 searches each root itself |
| Move choice | Up to 3 stable moves when safe | Top action only |

What these cost: no bluffs that rely on the opponent fearing positions we know are false;
roots are weighted by a one-ply judgement of the opponent's moves rather than by a
strategy the search worked out; in the PCFR+ search the opponent is modeled as forgetting
its past observations and the search sees only one reply deep; in the Stockfish search the
opponent is modeled as knowing the position.

## Data layout

The subgame (`subgame.py`) is four plies of structure stored as flat NumPy arrays:

    chance picks a root r            (uniform over the sampled roots)
    we pick a move a                 (one infoset: every root looks the same to us)
    the opponent picks a reply b     (infoset keyed by its observation and legal moves)
    leaf value                       (terminal result, else the heuristic)

Opponent nodes are indexed `j = r * n_actions + a`. Each opponent infoset owns a
contiguous block of "slots", one per legal reply, so `slot_infoset[s]` names the infoset
of slot `s` and `infoset_start` marks each block. A leaf is the pair (node `j`, slot).
`regret.py` runs regret matching over these slots with counterfactual values to maximize;
the solver negates them for the opponent, who minimizes our value.

The heuristic (`evaluation.py`) approximates a side's visible squares by the squares it
occupies or attacks. That is cheaper than the referee's exact visibility and misses pawn
pushes and en passant.

## Design choices

- **Flat arrays, not a tree walk.** The depth-2 game is stored as NumPy arrays and one PCFR+
  iteration is two `bincount` passes over the leaves, so a move gets thousands of iterations
  in Python. The Nash gap is about 0 every move.
- **Most of the budget builds roots.** Building one root costs 20 to 30 ms while the solve
  converges in a few hundred iterations, so 80% of the move time goes to sampling roots.
- **Legal replies in the infoset key.** Guarantees every node of an opponent infoset has the
  same actions, without relying on the observation to determine them.
- **Belief repair.** If the cap drops the true position and an observation leaves no
  survivor, the previous states are projected onto the observation instead of emptying P.
  A piece that has just come into view was guessed somewhere out of sight a move before,
  so the projection would count it twice: as many unseen pieces of that kind are taken
  out again (with two queens and eight pawns, Stockfish would refuse every state). The
  projection is then corrected by the two things the fog tells us through our pawns
  (`fit_to_view`): an unseen square straight ahead of a pawn of ours holds an opponent
  piece, and an unseen square it attacks holds none. The bot logs a repair count. A
  rebuilt set does not know about a possible en passant capture; if the tracker offers one
  that no state allows, the bot searches the other moves.
- **A sampled belief is kept wide.** P is exact until the cap or a repair drops states
  (`Belief.exact`). After that the true position is usually gone, and each revealing
  observation kills most of what is left. In one test game the set went from 1,500 states
  to 2 with 23 squares still unseen, and the Stockfish search, taking those 2 states as
  the truth, gave away a queen for a mate that was not there while 11 points ahead. So
  whenever a sampled set falls under 128 states it is topped up (`Belief.replenish`) with
  states that differ from existing ones by one to eight opponent moves made out of our
  sight (mostly one to three, castling included), each checked to produce exactly the
  current observation. After a repair, states that do not produce it are dropped as soon
  as one that does exists. An exact set is never touched: there, few states means we
  really know. In the log, `|P|=128~` marks a sample.
- **Time.** `min(remaining / 30 + 0.8 * increment, remaining / 5)` seconds per move. The belief
  update runs in `observe()`, on our clock, so the bot times it and subtracts it from the
  budget; each move's log line reports it as `belief_update`. If that leaves under 0.4 s
  while 20 s or more is on the clock, the move still gets 0.4 s of search: a slow belief
  update should not cost a whole move.
- **The belief follows the clock.** The update tries every move of every state, so its
  cost grows with the number of states, and nothing else in a move is as expensive: on
  the development machine a full set of 1,500 takes about a second, and up to three. On a
  slower machine that alone would exceed what a move may spend, leave nothing for the
  search and run the clock down. So the bot measures what an update costs per state and
  keeps the cap at what 40% of the move's time pays for (never under 128): a larger set
  is cut down (at random, or with weights the likeliest states first), and the cap goes
  back up when the clock allows.
  With plenty of time on a fast machine nothing changes.
- **Errors do not end the game.** An exception leaving `observe()` or `act()` exits the
  process, which the referee scores as a loss. The bot catches them and degrades in steps:
  if the belief update fails, the old states are projected onto the current observation
  (counted as a repair); if the search fails, has no usable belief, or has under 0.1 s (on
  a low clock, see Time), the bot plays a fallback move from the tracker's legal list (best
  capture that does not leave our king attacked by a visible piece). Tracebacks go to stderr.

- **Repetition avoidance.** The search has no memory, so when winning it can shuffle
  until the game is drawn by threefold repetition. A position can only repeat if our own
  pieces stand where they stood before, and those we always know, so the bot counts how
  often they have stood in each arrangement (at the start and after each move of ours).
  When the search value is above 0.1 and the top move goes back to an arrangement, the
  first time back costs it 0.05; a second time back may be the third occurrence, which is
  a draw, and costs half of what we are ahead by. The best move after the discount is
  played (`own_placement` and `choose_action` in `search.py`, logged as
  `repeat_avoided`). Nothing changes when we are not ahead. An earlier version counted
  the (observation, move) pairs it had played and missed repetitions reached by different
  moves: in one arena game a rook came to d5 three times from three squares and the game
  was drawn 13 points ahead.

Not modeled: the 100-ply and 1,000-ply draws, repetition inside the search tree, and exact
visibility in the heuristic. (The Stockfish search does see the 100-ply draw coming: each
state's count is passed to the engine.)

## Next

The paper's own steps, one at a time. The first has the largest effect among the paper's
ablations, and the others are in the order we plan to build them. The Stockfish search
averages over positions searched separately, which is not what Obscuro does; the PCFR+
search is the part with Obscuro's shape, and these build on it:

1. **Stockfish values at the leaves** of the PCFR+ tree in place of the material heuristic
   (the largest effect among the paper's ablations: the full program scored 81.9%
   against a version with a hand-made evaluation). The roots stay equally likely for
   now: weighting them by a model of the opponent is ours (see
   [Beyond the paper](#beyond-the-paper)), and the paper's own root weights come with
   step 4.
2. **GT-CFR expansion** instead of the fixed depth-2 tree (needs a general tree in place of
   the flat arrays; `regret.py` carries over unchanged).
3. **Purification over up to 3 stable moves**, so the bot mixes when it is safe to.
4. **Tree reuse with the Resolve / Maxmargin gadget**, which gives the paper's root weights.
5. **KLUSS roots**: add the histories the opponent cannot tell apart from ours.

Changes of our own come after these. They are collected under
[Beyond the paper](#beyond-the-paper).

### Building the next version

This part is the plan for whoever builds the next version. Nothing in it is built yet.

The next version is step 1 above: the PCFR+ search the bot already has, with Stockfish
scoring the leaves. It is called the base below. Our own ideas are added to the base
afterwards, one at a time, so that each one is measured on its own.

The arena gives the next upload its number. Until then the work happens in the working
bot, `bots/obscuro` with `fow/obscuro`, and `obscuro_v4` is the fixed opponent (see
`docs/versions.md`).

The versions so far, with the numbers the arena gave them (`docs/versions.md` has their
records):

- **v2** (`obscuro_v2`) plays the PCFR+ search and nothing else. It has no Stockfish.
- **v3** (`obscuro_v3`) adds the Stockfish search and plays it. From v3 on the PCFR+ search
  only runs when the Stockfish search has no answer.
- **v4** (`obscuro_v4`) adds the weights on the positions and the C++ helper that keeps
  all of them. It is the version in the arena, and the working bot is v4 with small fixes.
- **The next version** is v5 if it is the next upload. Its base is a hybrid: the search
  is v2's, with Stockfish at the leaves, and everything around the search is v4's (the
  set of positions, the C++ helper, the engine code). The base does not use v4's Stockfish
  search or v4's weights.

| | v2: the PCFR+ search (the backup since v3) | v4: the Stockfish search (plays today) | Next version: the base |
| --- | --- | --- | --- |
| What picks the move | The PCFR+ search | The Stockfish search, with the PCFR+ search only as backup | The PCFR+ search, with Stockfish scores |
| Positions it looks at | Up to 200 picked at random, all counted equally | Up to 256, picked by 256 draws by weight. The 64 drawn most often are searched | Same as v2 |
| Tree | One game over all positions: our move, then the reply (2 plies) | A separate Stockfish search for each position, usually 5 to 8 plies | Same as v2 |
| Score at the end of a line | Material plus squares seen | Stockfish | **Stockfish, as in v4, but one ply deep** |
| Opponent in the tree | Knows the position, except a move of ours it cannot see | Sees the whole board | Same as v2 |
| Rules in the tree | Fog of War | Ordinary chess after our first move | Same as v2 |
| Final pick | PCFR+ solves the game and the top move is played | Best weighted average, with a lost king counted as -1. Positions with our king attacked count six times | Same as v2 |
| Possible positions kept by | Python, a random sample of at most 1,500 once there are more | The C++ helper, all of them up to 200,000 | Same as v4 |
| Weights on the positions | None | From Stockfish's rating of the opponent's moves | Switched off, so positions count equally |
| Stockfish is used for | Nothing | Choosing the move and the weights | Scoring the leaves of the tree |

So the base is v2's search with one row changed: the score at the end of a line.

**The base alone is probably weaker than v4.** It looks two plies ahead plus a one-ply
Stockfish score, where v4's Stockfish search looks 5 to 8 plies ahead in each position. It
also runs without our weights. So the Stockfish search stays the search that plays, and
the base is built beside it behind a switch. The gain is expected from the deeper tree of
step 2 and from steps 4 and 5. None of it is measured.

### What the base changes, file by file

The v2 and v4 columns say what each file is in those versions. The last column says
whether the base uses the file, which version it takes it from, and what has to change.

| File | What it does | v2 | v4 | Next version: the base |
| --- | --- | --- | --- | --- |
| `bot.py` | Runs the game: updates the positions, calls a search, sends the move | Calls the PCFR+ search | Calls the Stockfish search first, and the PCFR+ search when that has no answer | **Used, from v4, with a change.** It gets a switch that makes the PCFR+ search play, for example `--search pcfr`. The default stays the Stockfish search |
| `subgame.py` | Builds the PCFR+ tree | Present | Identical to v2 | **Used, from v2, with the main change.** Leaves get their score from Stockfish through `engine.py` |
| `search.py` | Runs the PCFR+ search: picks positions, builds the tree, solves it | Present | The same search, plus the rule against repeating positions that came in v3 | **Used, from v4, with a small change.** It also takes the engine pool and hands it to the tree |
| `solver.py`, `regret.py` | The PCFR+ math | Present | The same, apart from two lines added to `regret.py` in v3 | **Used as it is.** The same files as in v4 |
| `evaluation.py` | Material plus squares seen | Scores the leaves | Identical to v2. Scores the leaves of the backup | **Not used,** except when there is no Stockfish |
| `engine.py` | Starts Stockfish and reads its scores | Not there | There since v3 | **Used as it is, from v4.** It now also scores the leaves, through the same `EnginePool` |
| `stockfish_search.py` | The Stockfish search | Not there | There since v3, with the weights added in v4 | **Not used by the base.** The file stays, because the Stockfish search keeps playing until the base wins |
| `opponent.py` | The weights: has Stockfish rate each move the opponent could have made | Not there | New in v4 | **Not used by the base.** The base runs with `--equal-odds`. The file comes back with the weights add-on |
| `belief.py` | Keeps the possible positions in Python | The only keeper | Used when the helper is missing or lost, and for repairs and top-ups | **Used as it is, from v4** |
| `position_set.py`, `positions.cpp` | Keep every possible position, in C++ | Not there | New in v4 | **Used as it is, from v4** |

What scoring the leaves with Stockfish takes:

1. **One Stockfish call per opponent node.** The paper runs Stockfish in MultiPV mode at
   depth 1 on a node, which gives a value for every child of that node in one call. In our
   tree the node is the position after our move, and its children are the leaves after
   each reply. `opponent.py` already makes this kind of call. The value Stockfish gives is
   for the opponent, so its sign is turned.
2. **Send the calls in batches.** `EnginePool.run` takes a list of jobs and a deadline.
   `SubgameBuilder` scores one leaf at a time today, so it has to collect the opponent
   nodes of a root first and then ask for all of them at once.
3. **Keep our own rules where the game differs from chess.** A position in which the
   opponent can take our king is a loss, and a reply that leaves the opponent's king
   capturable is a win. Both are already decided in `subgame.py` without an engine, and
   Stockfish does not list such replies. A reply that castles out of or through check is
   not listed either. It has to be scored from the position after it, as
   `stockfish_search.py` does for our own castling. A position that `engine_accepts`
   rejects cannot be sent, so such a root is left out.
4. **Decide on the rising term.** `cp_value` in `engine.py` adds a small term that keeps
   growing with the engine's score (see [In the bot now](#in-the-bot-now)). The leaf values
   come from that function, so the term is either kept there on purpose or taken out.
5. **Set the time split again.** `BUILD_SHARE` and `MAX_ROOTS` in `search.py` were chosen
   for a tree that costs 20 to 30 ms a root in Python. A root now also costs one engine
   call for each move of ours. Measure it before choosing new numbers.
6. **Run with `--equal-odds`.** With the weights on, the helper hands Python a sample
   drawn by weight once the set has more than 256 positions. The roots would then follow
   the weights without anyone having decided that.
7. **Test the key behaviours** with the scripted engine in `tests/fake_uci_engine.py`: a
   leaf gets the engine's value with the sign turned, a leaf decided by a king capture
   stays at +1 or -1 without an engine call, and without an engine the search scores by
   material as it does today.

### Add-ons, one at a time

Each of these is off in the base. Turn one on, compare it with the base, and keep it only
if it wins.

| Add-on | Before (the base) | After | Where the code is | What we know |
| --- | --- | --- | --- | --- |
| Weights on the positions | Every root counts the same | A root counts by its weight from the opponent model | The weights exist (`opponent.py`, `positions.cpp`). `subgame.py` gives every root an equal share in `root_weight` and would take the weights there. Run without `--equal-odds` | A [separate local two-ply trial](experiments/weighted-pcfr.md) scored 77-0-43 against the unweighted hybrid, then 39-2-79 against frozen v4 at 36+0.4. That implementation was never uploaded and is not added by this report |
| Six times the weight where our king is attacked | No extra weight | A root in which our king is attacked counts six times | `ATTACKED_WEIGHT` in `stockfish_search.py`. The tree would multiply `root_weight` by it | In the Stockfish search with the full weighted set the factor mattered little on replayed games |
| A deeper Stockfish search at the leaves | Depth 1 | Depth 2 or more | The depth of the leaf job | Nothing is measured. It costs time per root, so the tree gets fewer roots |
| Clear the engines' memory before the weights are asked | The weights depend on what the engines searched before | The weights are repeatable | `opponent.py`, by sending `ucinewgame` first | It makes the weights repeatable to within a few tenths of a percent. Whether the bot then plays better is not known. Only useful together with the weights |
| An opponent model fitted to the teams we meet | The model rates moves as good chess would | Checks and captures are rated likelier, or each opponent's habits are fitted from public replays | `opponent.py` | Not built. Only useful together with the weights |

Three things need no decision:

- The rule against repeating positions (`choose_action` in `search.py`) is already part of
  the PCFR+ search. Keep it on in every stage, so that two stages differ in one thing only.
- The repairs and top-ups of the position set and the fallback move stay as they are.
- The risk formula of the Stockfish search needs no add-on. In the tree a move that loses
  the king in a position is worth -1 there, which is what that formula works out.

### The comparisons to run

Play the matches as `docs/versions.md` describes: both listing orders, at least 60 games
each way, at 36+0.4, each bot with its own build and with `FOW_STOCKFISH` and
`FOW_POSITIONS` unset.

| Stage | Play | Against | The question |
| --- | --- | --- | --- |
| 1 | The base | The PCFR+ search with material leaves | Do Stockfish leaves beat material leaves? They should, clearly. If they do not, something is wrong in the base |
| 2 | The base | `obscuro_v4` | How far behind the Stockfish search is the base? |
| 3 | The base with one add-on | The base | Does that add-on help? One match for each add-on |
| 4 | The base with the add-ons that won | `obscuro_v4` | Is it stronger than what plays in the arena? |

Stages 1 and 3 need two settings of the working bot in one match. `tools/tournament.py`
accepts the path of a `run.sh`, so a folder that holds only a `run.sh` starting
`bots/obscuro/bot.py` with the flags of one setting is enough. Give it a name without a
version number. None is set up yet.

Reading a result: over 120 games the score of two equal bots still moves by about 4.5
points up or down (one standard error), so a score under 59% is not a result. Results here
also come in streaks (see `docs/versions.md`), so repeat a match before believing it.

Upload a new version only when it wins stage 4 by that measure. The arena record is the
final word. After the upload, freeze the version with the steps in `docs/versions.md`.

## Beyond the paper

The plan is to build the paper's algorithm as it stands (the steps under [Next](#next))
and only then add changes of our own. This is the list of those changes, kept so that
none is lost and none slips in early. An entry says what the change is, what we know
about it and where it stands. Choices that the paper leaves open and every version has to
make (the time per move, a set too large to enumerate on our clock, two cores instead of
six) are not listed here; they are in
[Differences from the paper](#differences-from-the-paper) and
[Design choices](#design-choices).

"Replay" means our side of 100 public arena games (2,675 decisions) replayed against the
true boards with the full weighted set, as in [The position set](#the-position-set): the
average value lost by the chosen move, and how many chosen moves lose the king. As it
stands the bot loses 0.0376 and 46 kings there. Where an entry compares other beliefs it
says so. These are estimates made without playing; only games settle whether a change
helps.

### In the bot now

None of these is in the paper. It has no model of the opponent ("Obscuro does not know or
attempt to model the opponent"), no rule about king safety or checks, no veto on risky
moves (its one safety test only decides whether it may mix between moves), and no rule
about repetition. When the paper's search goes in, each of them is dropped unless it is
brought back from this list on purpose.

- **Weighted belief** (`opponent.py`; see [Weighted belief](#weighted-belief)). Replay:
  value lost 0.048 without weights and 0.041 with them (both on a Python belief capped
  at 800 states), 0.038 with the full set. Against teams rated under 1600 the weights
  alone gain nothing (0.045 to 0.043); with the full set the figure there is 0.039. The
  paper names "sampling from an infoset using a model of opponent behavior instead of
  doing so uniformly" as future work, and this is one way of doing it. Two known
  weaknesses: it rates the opponent's moves as ordinary chess would, and its odds depend
  on what the engines searched earlier in the game (see "Weights that do not depend on
  what the engines searched before" below).
- **A state in which the opponent could have taken our king and did not keeps 2% of its
  weight** (`KING_MISS` in `opponent.py`). Only states left by a repair can be in that
  case: the exact update drops them, since the game would have ended.
- **States with our king attacked count six times** (`ATTACKED_WEIGHT` in
  `stockfish_search.py`; see [Stockfish search](#stockfish-search)). It covers only a king
  that is attacked now, by a piece we may not see. Of the 57 games lost by king capture
  whose replays we have (of about 300 on record), that was the case in 20: the king was
  attacked by an unseen piece and our move did not deal with it. In 16 the king was
  checked by a piece in view, took it, and was taken by an unseen piece that guarded it.
  In 9 the king, not in check, stepped into an unseen attack; in 4 we moved the piece
  that shielded it; in 1 it left an unseen check for a square another unseen piece
  attacked; in 7 no safe move was left. With the full weighted set the factor matters
  little (replay: 0.0373 and 43 kings without it, 0.0377 and 45 with a factor of 2,
  0.0390 and 46 with 12).
- **The Stockfish search as a whole**: the average of separate searches of each position,
  each with full knowledge, `value = -risk + (1 - risk) * mean`. It will take a move that
  gains a little in most positions and loses the king in one. In one arena game, lost in
  nine plies, the bot held 13 positions; in one of them a queen it could not see was
  aimed at its king through its own knight. Taking a pawn with that knight had the best
  average even with the 13 counted equally (+0.21, against +0.18 and +0.11 for the other
  two captures), and in 32 replays of the game through its own code the bot played it
  17 times.
- **The search looks only at positions that receive one of its 256 draws**
  (`SCAN_STATES`). A position with under 0.4% of the weight can go unseen, even in a set
  of 13.
- **Repetition rule when ahead** (`choose_action` in `search.py`; see
  [Design choices](#design-choices)).
- **Positions invented to fill a cut-down set** (`Belief.replenish` and the repair; see
  [Design choices](#design-choices)), and en passant captures that no held position
  allows being left out of the candidate moves after a repair. Needed only once a cut
  set runs thin or empties: about 1% of the replayed decisions (the set itself is cut in
  15%).
- **A rising term on the value scale** (`cp_value` in `engine.py`): a small part of the
  value keeps growing with the engine's score, so that the larger of two winning scores
  still counts for more. It sits in the code that the leaf values of step 1 under
  [Next](#next) will come from, so it has to be taken out or kept there on purpose.
- **The fallback move** (`_fallback_move` in `bot.py`): when a search fails or has under
  0.1 s, the best capture by piece value that does not walk into a visible attack.

### Tried and dropped

- **A lower factor for attacked states once the belief has weights** (2 instead of 6).
  Replay says it makes no difference; in eight local games the bot twice lost its king to
  a queen check that the weights put at 2%, so the 6 was kept.
- **A margin on the risk of losing the king**: the risk raised by one or two standard
  errors of its estimate, or its odds doubled or tripled. Taken out when we decided to
  follow the paper. Replay: 42 to 46 kings lost and 0.0387 to 0.0390, so no better. (On
  an earlier belief, capped at 800 states and with a factor of 2, it had looked better:
  48 kings down to 32.)
- **Mixing the weights half and half with equal odds in the search, or flattening them.**
  No better on the replayed games.
- **Counting (observation, move) pairs to avoid repetition.** It missed repetitions
  reached by different moves and was replaced by the present rule.

### Not built

- **No move that loses the king in any position held**, when some other move loses it in
  none. A stopgap for the game described above, where it would have changed the move.
  The replay could only test it on the positions the search looked at, which in most
  decisions are fewer than the set holds, so as worded it also needs "Look at every
  position when the set is small" below. Replay: kings lost 46 down to 34, value lost
  0.0376 up to 0.0389 (worse by 0.0014, with a standard error of 0.0004): it saves kings
  and gives up more than that elsewhere, by this measure. Applied only to an exact set of
  at most 256 positions: 42 kings and 0.0383. What it stands in for is step 4 under
  [Next](#next). There a move is not
  judged by its average over the positions: what it gives away in one of them is not
  made up for by what it gains in another, and either the opponent picks the position
  (Maxmargin) or each position keeps at least half an equal share of the weight
  (Resolve). The paper itself has no such veto and says that "strong play in FoW chess
  involves calculated risk-taking".
- **Count a position six times for a move that loses the king in it**, as every move
  already is when the king is attacked there. It would reach the 13 of 57 losses in which
  the king was not attacked at the time (9 of the 20 from the two latest uploads).
  Neither factor touches the 16 in which the king took a checking piece that an unseen
  piece guarded. Replay: kings lost 46 down to 36, value lost 0.0376 up to 0.0383 (a
  difference of 0.0007, with a standard error of 0.0005).
- **An opponent model that fits the opponents we meet.** Built: the belief net
  (see [The belief net](#the-belief-net)) learns where the pieces really stand from the
  arena's replays and is used as a factor on the weights. The rest of this entry is as it
  was. The present model models good
  chess, and on its own gains nothing against the weaker teams. In the game above the
  opponent gave an easily blocked check from an unseen square and then took a pawn; the
  model put the real position at about 1% in a typical replay, where equal odds give
  7.7%. Two forms: make checks and captures likelier than Stockfish rates them, or fit
  each opponent's habits from the arena's public replays, which show the true boards.
  The paper does neither: it plays for equilibrium and does not try to exploit an
  opponent.
- **Weights that do not depend on what the engines searched before.** The opponent model
  asks for one-ply scores from the same engine processes that have just searched our
  move, and Stockfish carries its history tables (not only its hash table) from one
  search to the next, which shifts those scores. Replaying one game, the real position
  got about 7% after Black's third move from engines that had searched nothing, the same
  in every run, and between 1.4% and 22% after the bot's own searches (about 3% in a
  typical replay). Sending `ucinewgame` before the model is asked (a few milliseconds
  per engine) makes the weights repeatable to within a few tenths of a percent, as does
  Stockfish's "Clear Hash" option; re-making the hash table alone does not. Whether the
  bot then plays better is not known.
- **Look at every position when the set is small**, instead of only those that receive a
  draw (see above).
- **A deeper Stockfish search at the leaves** of the paper's tree. The paper uses depth
  1 and grows a tree of about a million nodes in five seconds; on two cores ours will be
  far smaller and could afford more per leaf. Nothing measured.
- **The paper's own suggestions**: sampling positions by a model of the opponent (the
  weighted belief is one), and a learned evaluation in place of Stockfish.
