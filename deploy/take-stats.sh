#!/usr/bin/env bash
# On the server: how far through the mark were the LP levels our bot took?
sudo python3 - /var/lib/fvbot/journal.jsonl <<'PY'
import json, sys
from decimal import Decimal as D
rows = [json.loads(l) for l in open(sys.argv[1])]
mark, t0, takes = None, rows[0]["t"], []
for r in rows:
    if r["kind"] == "state" and r.get("mark"):
        mark = D(r["mark"])
    if r["kind"] == "sent" and r.get("why") == "take" and r.get("ok") and mark:
        px = D(r["price"])
        bps = (mark - px) / mark * 10000 if r["side"] == "BUY" else (px - mark) / mark * 10000
        takes.append((r["t"], r["side"], r["qty"], float(bps)))
hours = (rows[-1]["t"] - t0) / 3.6e6
st = [r for r in rows if r["kind"] == "state"]
print(f"window_hours={hours:.2f} takes={len(takes)} first_equity={st[0]['equity']} last_equity={st[-1]['equity']}")
if takes:
    b = sorted(t[3] for t in takes)
    print(f"through_mark_bps min={b[0]:.1f} median={b[len(b)//2]:.1f} max={b[-1]:.1f}")
    lat = [r for r in rows if r["kind"] == "sent"]
    gaps = [(b2["t"] - a["t"]) for a, b2 in zip(lat, lat[1:]) if 0 < b2["t"] - a["t"] < 5000]
    gaps.sort()
    print(f"signed_action_spacing_ms median={gaps[len(gaps)//2] if gaps else None}")
PY
