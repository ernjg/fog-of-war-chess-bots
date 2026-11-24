# The belief net

A model of where the opponent's hidden pieces stand, learned from the arena's public
replays (which carry the true boards). The bot uses it to weight the exact position set
(`fow/obscuro/prior.py`, the helper's `prior` command, `--prior-tau` in `bots/obscuro/bot.py`).

Scripts, in the order they are used. Training needs PyTorch (a separate venv; the bot
itself runs the net with NumPy):

```sh
python fetch_all_teams.py <dir> 4000              # recent replays of every team, gzipped
python build_belief_dataset.py out.npz <dir>/replays ../../data/net/replays   # both sides of every game
python train_belief.py --data out.npz --out run1 --epochs 6
python export_belief.py run1/best.pt out.npz ../../bots/obscuro/belief_net.npz ref.npz
python verify_belief.py ../../bots/obscuro/belief_net.npz ref.npz out.npz 30 <dir>/replays ../../data/net/replays
python eval_prior.py ../../bots/obscuro/belief_net.npz eval.json 30 <our replays dir>   # offline, against true boards
FOW_EVAL_TEAM=run.sh python eval_prior.py ... <tools/tournament.py --data dirs>  # the same on local replays, our side being the bot named run.sh
python read_eval.py eval.json   # P(true), log-score, king-attack tail and effective sample size per weighting
```

Rows: what a side saw when it was to move (the planes of `fow/obscuro/style.py`'s
`ViewMemory`: the last three views, the opponent's pieces last seen on squares now hidden
and for how long, the move number, the opponent's piece counts), and the opponent's piece
on every square. The loss is the cross-entropy on the squares the side could not see.
