"""Download recent public replays of every team (no token). Gzipped, restartable."""
import gzip, json, os, subprocess, sys, time
out, want_n = sys.argv[1], int(sys.argv[2])
BASE = "https://6s890.lids.mit.edu/api"
def get(url):
    for attempt in range(8):
        raw = subprocess.run(["curl", "-s", "-A", "curl", "--max-time", "30", url], capture_output=True, text=True).stdout
        try:
            data = json.loads(raw)
            if "error" not in data: return data
        except Exception: pass
        time.sleep(5 + 5 * attempt)
    return None
listing = os.path.join(out, "list.json")
if os.path.exists(listing): games = json.load(open(listing))
else:
    games, cursor = [], None
    while len(games) < want_n:
        page = get(f"{BASE}/games?limit=50&sort=played&order=desc&colors=any" + (f"&cursor={cursor}" if cursor else ""))
        if not page or not page["games"]: break
        games += page["games"]; cursor = page.get("nextCursor")
        if not cursor: break
        time.sleep(0.5)
    json.dump(games, open(listing, "w"))
print(len(games), "listed", flush=True)
done = 0
for g in games:
    dest = os.path.join(out, "replays", g["id"] + ".json.gz")
    if os.path.exists(dest): continue
    data = get(f"{BASE}/games/{g['id']}")
    if data is None or "frames" not in data: print("skipped", g["id"], flush=True); continue
    tmp = f"{dest}.tmp"
    with gzip.open(tmp, "wt") as f: json.dump(data, f)
    os.replace(tmp, dest); done += 1
    if done % 200 == 0: print(done, "saved", flush=True)
    time.sleep(0.4)
print("finished", done, flush=True)
