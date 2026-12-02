"""Replay a sample_market.py recording through the bot on the simulator.

    python tools/backtest.py data/market-2026-12-02.jsonl [config.json]

Fill model: each new public trade is another trader's taker order; if it
went through our resting quote's price, our quote (one tick inside the LP)
fills first. Conservative in that it ignores takers that would have been
attracted by our better price but did not trade at the LP's.
"""
import asyncio
import json
import os
import sys
import tempfile
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fvbot.config import Config  # noqa: E402
from fvbot.exchange import SimExchange  # noqa: E402
from fvbot.runner import Bot, Journal  # noqa: E402


async def replay(path: str, cfg: Config) -> dict:
    rows = [json.loads(line) for line in open(path, encoding="utf-8")]
    rows = [r for r in rows if "error" not in r and r.get("mark")]
    ex = SimExchange()
    jpath = os.path.join(tempfile.mkdtemp(), "bt.jsonl")
    bot = Bot(ex, cfg, Journal(jpath), live=True)
    seen: set[str] = set()
    start_ms = int(rows[0]["t"] * 1000)
    for r in rows:
        trades = r.get("trades") or []
        fresh = [t for t in trades if t["trade_id"] not in seen]
        seen.update(t["trade_id"] for t in trades)
        now = int(r["t"] * 1000)
        ex.set_market(now, r["mark"], [(b["price"], b["quantity"]) for b in r["bids"]],
                      [(a["price"], a["quantity"]) for a in r["asks"]], int(r["mark_ms"]))
        for t in sorted(fresh, key=lambda t: int(t["trade_id"])):
            if int(t["timestamp_ms"]) >= start_ms:
                ex.external_trade(t["side"], t["price"], t["quantity"])
        await bot.step()
    st = ex.state()
    maker = sum((f.price * f.quantity for f in ex.fills if f.role == "maker"), Decimal(0))
    taker = sum((f.price * f.quantity for f in ex.fills if f.role == "taker"), Decimal(0))
    return {"snapshots": len(rows), "minutes": round((rows[-1]["t"] - rows[0]["t"]) / 60, 1),
            "fills": len(ex.fills), "maker_volume": str(maker), "taker_volume": str(taker),
            "position": str(st.position), "equity_change": str(st.equity - Decimal("10000")),
            "orders_sent": sum(1 for a in ex.sent if a["type"] == "place"),
            "cancels_sent": sum(1 for a in ex.sent if a["type"] == "cancel")}


if __name__ == "__main__":
    cfg = Config.load(sys.argv[2] if len(sys.argv) > 2 else None)
    print(json.dumps(asyncio.run(replay(sys.argv[1], cfg)), indent=2))
