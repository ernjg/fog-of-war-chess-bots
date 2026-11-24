"""Write the belief net as plain arrays (batch norm folded) for a NumPy forward pass, plus
reference rows to check the NumPy code: export_belief.py best.pt data.npz out.npz ref.npz"""
import sys
import numpy as np, torch
from train_belief import Net, planes
ckpt = torch.load(sys.argv[1], map_location="cpu")
net = Net(ckpt["blocks"], ckpt["channels"]); net.load_state_dict(ckpt["model"]); net.eval()
def fold(conv, norm):
    scale = norm.weight / torch.sqrt(norm.running_var + norm.eps)
    return (conv.weight * scale.view(-1, 1, 1, 1)).detach().numpy().astype(np.float32), (norm.bias - norm.running_mean * scale).detach().numpy().astype(np.float32)
out = {}
out["stem_w"], out["stem_b"] = fold(net.stem[0], net.stem[1])
for i, block in enumerate(net.tower):
    out[f"block{i}_a_w"], out[f"block{i}_a_b"] = fold(block.a, block.na)
    out[f"block{i}_b_w"], out[f"block{i}_b_b"] = fold(block.b, block.nb)
out["hidden_w"] = net.hidden.weight.detach().numpy().astype(np.float32).reshape(7, -1)
out["hidden_b"] = net.hidden.bias.detach().numpy().astype(np.float32)
out["blocks"] = np.array(ckpt["blocks"]); out["channels"] = np.array(ckpt["channels"])
np.savez(sys.argv[3], **out)
raw = np.load(sys.argv[2]); rows = np.arange(0, min(len(raw["view"]), 40000), 1000)
data = {k: torch.from_numpy(raw[k][rows]) for k in ("view", "after", "before", "seen", "age", "moveno", "counts")}
with torch.no_grad():
    x = planes(data); logits = net(x)
np.savez(sys.argv[4], rows=rows, planes=x.numpy().astype(np.float32), logits=logits.numpy().astype(np.float32))
print("exported", sum(v.size for v in out.values()), "numbers;", len(rows), "reference rows")
