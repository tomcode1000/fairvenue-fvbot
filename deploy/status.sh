#!/usr/bin/env bash
# On the server: one-screen status of the live bot (read-only).
J=/var/lib/fvbot/journal.jsonl
echo "service: $(systemctl is-active fvbot)  since: $(systemctl show fvbot -p ActiveEnterTimestamp --value)"
sudo cat /var/lib/fvbot/day-state.json 2>/dev/null; echo
sudo python3 - "$J" <<'PY'
import json, sys, collections
rows = [json.loads(l) for l in open(sys.argv[1])]
st = [r for r in rows if r["kind"] == "state"]
print("first equity", st[0]["equity"], "| last equity", st[-1]["equity"], "| pos", st[-1]["pos"],
      "| day_pnl", st[-1]["day_pnl"])
sent = [r for r in rows if r["kind"] == "sent"]
c = collections.Counter((r.get("op"), r.get("why"), "ok" if r.get("ok") else r.get("code")) for r in sent)
for k, v in c.most_common(12):
    print(f"{v:6d}  {k}")
errs = collections.Counter(r.get("code") or r.get("error") for r in rows if r["kind"] == "error")
print("errors:", dict(errs))
print("blocked:", collections.Counter(str(r["why"]) for r in rows if r["kind"] == "blocked").most_common(3))
print("fee_mode sends:", [(r.get("mode"), r.get("ok"), r.get("code")) for r in sent if r.get("op") == "fee_mode"][-3:])
PY
