"""Summarize a sample_market.py recording: LP refresh rate, spread, mark vs book."""
import json, sys
from decimal import Decimal as D

rows = [json.loads(l) for l in open(sys.argv[1]) if '"error"' not in l]
errs = sum(1 for l in open(sys.argv[1]) if '"error"' in l)
spreads, offs, stale, ladders, marks = [], [], 0, [], []
last_ladder, refresh_t = None, []
for r in rows:
    if not r["bids"] or not r["asks"]:
        continue
    bb, ba, m = D(r["bids"][0]["price"]), D(r["asks"][0]["price"]), D(r["mark"])
    mid = (bb + ba) / 2
    spreads.append(float((ba - bb) / mid * 10000))
    offs.append(float((mid - m) / m * 10000))
    if ba < m * D("0.9998") or bb > m * D("1.0002"):
        stale += 1
    lad = (r["bids"][0]["price"], r["asks"][0]["price"], len(r["bids"]), len(r["asks"]))
    if lad != last_ladder:
        refresh_t.append(r["t"]); last_ladder = lad
    marks.append((r["t"], float(m), int(r["mark_ms"])))
n = len(spreads)
dur = rows[-1]["t"] - rows[0]["t"]
gaps = [b - a for a, b in zip(refresh_t, refresh_t[1:])]
mark_changes = sum(1 for a, b in zip(marks, marks[1:]) if a[1] != b[1])
mark_age = [ (r["t"]*1000 - int(r["mark_ms"]))/1000 for r in rows]
trades = {t["trade_id"] for r in rows for t in r.get("trades", [])}
print(f"samples {n} over {dur/60:.1f} min, errors {errs}")
print(f"spread bps: min {min(spreads):.2f} med {sorted(spreads)[n//2]:.2f} max {max(spreads):.2f}")
print(f"book mid - mark bps: min {min(offs):.2f} med {sorted(offs)[n//2]:.2f} max {max(offs):.2f}")
print(f"samples with a level >=2bp through mark: {stale}")
print(f"ladder changes {len(refresh_t)}; median gap {(sorted(gaps)[len(gaps)//2] if gaps else float('nan')):.1f}s")
print(f"mark changes {mark_changes}; mark range {min(m[1] for m in marks):.1f}..{max(m[1] for m in marks):.1f}")
print(f"mark age s: med {sorted(mark_age)[len(mark_age)//2]:.1f} max {max(mark_age):.1f}")
print(f"distinct last-trade ids seen: {sorted(trades, key=int)[:3]}..{sorted(trades, key=int)[-3:]} ({len(trades)})")
