import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

from backtest import replay  # noqa: E402

from fvbot.config import Config  # noqa: E402

BIDS = [{"price": "60203.4", "quantity": "0.001"}, {"price": "60202.4", "quantity": "0.001"}]
ASKS = [{"price": "60243.4", "quantity": "0.001"}, {"price": "60244.4", "quantity": "0.001"}]


def row(t, trades=()):
    return {"t": t, "mark": "60220", "mark_ms": str(int(t * 1000)), "bids": BIDS, "asks": ASKS,
            "trades": list(trades)}


def test_replay_fills_quotes_from_public_trades(tmp_path):
    t0 = 1_796_200_000.0
    sell = {"trade_id": "10", "side": "SELL", "price": "60203.4", "quantity": "0.002",
            "timestamp_ms": str(int((t0 + 2) * 1000))}
    buy = {"trade_id": "11", "side": "BUY", "price": "60243.4", "quantity": "0.002",
           "timestamp_ms": str(int((t0 + 4) * 1000))}
    old = {"trade_id": "9", "side": "SELL", "price": "60000", "quantity": "1",
           "timestamp_ms": str(int((t0 - 100) * 1000))}
    rows = [row(t0, [old]), row(t0 + 2, [sell, old]), row(t0 + 4, [buy, sell, old]),
            row(t0 + 6, [buy, sell, old])]
    p = tmp_path / "m.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows))
    r = asyncio.run(replay(str(p), Config()))
    assert r["fills"] == 2 and r["position"] == "0.000"
    assert float(r["equity_change"]) > 0 and float(r["taker_volume"]) == 0
