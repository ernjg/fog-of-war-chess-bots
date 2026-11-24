"""Train the belief net: from what a side saw (the planes of fow/obscuro/style.py), the
opponent's piece on each square it cannot see. Loss and metrics only on hidden squares.
Games are split, not rows.

    python train_belief.py --data gg_belief.npz --out run1 --epochs 10
"""
import argparse, json, os, time
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

PLANES = 14 * 3 + 6 + 1 + 1 + 6


def planes(batch):
    parts = [F.one_hot(batch[k].long(), 14).permute(0, 2, 1) for k in ("view", "after", "before")]
    parts.append(F.one_hot(batch["seen"].long(), 7).permute(0, 2, 1)[:, 1:])
    parts.append((batch["age"].float() / 20).clamp(max=1).unsqueeze(1))
    size = batch["view"].shape[0]
    parts.append((batch["moveno"].float() / 60).clamp(max=1).view(size, 1, 1).expand(size, 1, 64))
    scale = torch.tensor([8, 2, 2, 2, 1, 1], device=batch["view"].device).float()
    parts.append((batch["counts"].float() / scale).view(size, 6, 1).expand(size, 6, 64))
    return torch.cat([p.float() for p in parts], 1).view(size, PLANES, 8, 8)


class Block(nn.Module):
    def __init__(self, channels):
        super().__init__()
        self.a = nn.Conv2d(channels, channels, 3, padding=1, bias=False)
        self.b = nn.Conv2d(channels, channels, 3, padding=1, bias=False)
        self.na, self.nb = nn.BatchNorm2d(channels), nn.BatchNorm2d(channels)

    def forward(self, x):
        return F.relu(x + self.nb(self.b(F.relu(self.na(self.a(x))))))


class Net(nn.Module):
    def __init__(self, blocks=6, channels=64):
        super().__init__()
        self.stem = nn.Sequential(nn.Conv2d(PLANES, channels, 3, padding=1, bias=False), nn.BatchNorm2d(channels), nn.ReLU())
        self.tower = nn.Sequential(*[Block(channels) for _ in range(blocks)])
        self.hidden = nn.Conv2d(channels, 7, 1)

    def forward(self, x):
        return self.hidden(self.tower(self.stem(x))).view(x.shape[0], 7, 64)


def run(args):
    torch.manual_seed(args.seed)
    device = torch.device(args.device if args.device != "auto" else ("mps" if torch.backends.mps.is_available() else "cpu"))
    raw = np.load(args.data)
    keys = ("view", "after", "before", "seen", "age", "moveno", "counts", "truth")
    data = {k: torch.from_numpy(raw[k]) for k in keys}
    games = np.unique(raw["game"])
    rng = np.random.default_rng(args.seed)
    held = set(rng.choice(games, max(1, int(len(games) * args.held_out)), replace=False).tolist())
    is_val = torch.from_numpy(np.isin(raw["game"], list(held)))
    train_idx, val_idx = torch.nonzero(~is_val).squeeze(1), torch.nonzero(is_val).squeeze(1)
    if args.limit: train_idx = train_idx[torch.randperm(len(train_idx))[:args.limit]]
    data = {k: v.to(device) for k, v in data.items()}
    net = Net(args.blocks, args.channels).to(device)
    weights = sum(p.numel() for p in net.parameters())
    steps = args.epochs * ((len(train_idx) + args.batch - 1) // args.batch)
    opt = torch.optim.AdamW(net.parameters(), lr=args.lr, weight_decay=args.decay)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=args.lr, total_steps=steps, pct_start=0.1)
    os.makedirs(args.out, exist_ok=True)
    json.dump(dict(vars(args), planes=PLANES, weights=weights, train_rows=len(train_idx), val_rows=len(val_idx), games=len(games)),
              open(os.path.join(args.out, "settings.json"), "w"), indent=1)
    print(f"{len(games)} games, {len(train_idx)} training rows, {len(val_idx)} held-out rows, {weights} weights, device {device}", flush=True)

    def losses(idx):
        batch = {k: v[idx] for k, v in data.items()}
        logits = net(planes(batch))
        hidden = (batch["view"] == 13)
        ce = F.cross_entropy(logits, batch["truth"].long(), reduction="none")  # (B, 64)
        per_square = (ce * hidden).sum() / hidden.sum().clamp(min=1)
        per_row = (ce * hidden).sum(1)                                          # -log p(true hidden config)
        with torch.no_grad():
            occupied = hidden & (batch["truth"] > 0)
            guess = logits.argmax(1)
            hit = ((guess == batch["truth"].long()) & occupied).sum()
            # a uniform-over-7 baseline per hidden square for reference
        return per_square, per_row.sum(), hit, occupied.sum(), hidden.sum()

    best_loss, began = 1e9, time.monotonic()
    log = open(os.path.join(args.out, "log.txt"), "a")
    for epoch in range(1, args.epochs + 1):
        net.train()
        order = train_idx[torch.randperm(len(train_idx))].to(device)
        total = seen = 0.0
        for start in range(0, len(order), args.batch):
            idx = order[start:start + args.batch]
            loss, _, _, _, _ = losses(idx)
            opt.zero_grad(set_to_none=True); loss.backward(); opt.step(); sched.step()
            total += loss.item() * len(idx); seen += len(idx)
        net.eval()
        vsq = vrow = hit = occ = hid = 0.0
        with torch.no_grad():
            vdev = val_idx.to(device)
            for start in range(0, len(vdev), 4096):
                idx = vdev[start:start + 4096]
                a, b, c, d, e = losses(idx)
                vsq += a.item() * e.item(); vrow += b.item(); hit += c.item(); occ += d.item(); hid += e.item()
        n = len(val_idx)
        line = (f"epoch {epoch:3d}  train nll/sq {total / seen:.4f}  held-out nll/sq {vsq / hid:.4f}  nll/row {vrow / n:.3f}  "
                f"piece-square top-1 {100 * hit / occ:.1f}%  hidden sq/row {hid / n:.1f}  {time.monotonic() - began:.0f}s")
        print(line, flush=True); log.write(line + "\n"); log.flush()
        if vsq / hid < best_loss:
            best_loss = vsq / hid
            torch.save({"model": net.state_dict(), "blocks": args.blocks, "channels": args.channels, "planes": PLANES,
                        "nll": best_loss, "epoch": epoch}, os.path.join(args.out, "best.pt"))
    print(f"kept best held-out nll/sq {best_loss:.4f}; total {time.monotonic() - began:.0f}s", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--data", required=True); p.add_argument("--out", required=True)
    p.add_argument("--epochs", type=int, default=10); p.add_argument("--blocks", type=int, default=6)
    p.add_argument("--channels", type=int, default=64); p.add_argument("--batch", type=int, default=1024)
    p.add_argument("--lr", type=float, default=3e-3); p.add_argument("--decay", type=float, default=1e-4)
    p.add_argument("--held-out", type=float, default=0.05); p.add_argument("--seed", type=int, default=1)
    p.add_argument("--device", default="auto"); p.add_argument("--limit", type=int, default=0)
    run(p.parse_args())
