import asyncio
import json
from decimal import Decimal as D

import pytest

from fvbot.config import Config
from fvbot.exchange import SimExchange, state_from_view
from fvbot.model import BUY, SELL
from fvbot.runner import Bot, Journal

from helpers import LP_ASKS, LP_BIDS

NOW = 1_796_200_000_000


def run(coro):
    return asyncio.run(coro)


def sim(mark="60220"):
    ex = SimExchange()
    ex.set_market(NOW, mark, LP_BIDS, LP_ASKS)
    return ex


def order(side, price, qty, tif="GTC", post_only=True, reduce_only=False):
    return {"type": "place", "order": {"symbol": "BTCUSDC", "side": side, "order_type": "LIMIT",
                                       "time_in_force": tif, "price": price, "quantity": qty,
                                       "reduce_only": reduce_only, "post_only": post_only}}


# --- simulator money paths ---------------------------------------------------

def test_post_only_rests():
    ex = sim()
    r = run(ex.send(order(BUY, "60210.0", "0.002")))
    assert r["ok"] and len(ex.orders) == 1


def test_post_only_crossing_is_rejected():
    ex = sim()
    r = run(ex.send(order(BUY, "60243.4", "0.001")))
    assert not r["ok"] and r["code"] == "rejected" and not ex.orders


def test_off_grid_price_is_refused():
    ex = sim()
    assert run(ex.send(order(BUY, "60210.05", "0.001")))["code"] == "invalid_order"
    assert run(ex.send(order(BUY, "60210.0", "0.0015")))["code"] == "invalid_order"


def test_ioc_takes_levels_and_charges_taker_fee():
    ex = sim()
    run(ex.send(order(BUY, "60244.4", "0.002", tif="IOC", post_only=False)))
    assert ex.position == D("0.002")
    assert ex.entry == (D("60243.4") + D("60244.4")) / 2
    fee = (D("60243.4") + D("60244.4")) * D("0.001") * D("0.00012")
    assert ex.wallet == D("10000") - fee
    assert not ex.orders


def test_ioc_remainder_does_not_rest():
    ex = sim()
    run(ex.send(order(BUY, "60243.4", "0.005", tif="IOC", post_only=False)))
    assert ex.position == D("0.001") and not ex.orders


def test_external_taker_fills_our_bid_first():
    ex = sim()
    run(ex.send(order(BUY, "60210.0", "0.002")))
    ex.external_trade(SELL, "60203.4", "0.001")
    assert ex.position == D("0.001") and ex.fills[-1].role == "maker"
    assert ex.fills[-1].price == D("60210.0")


def test_round_trip_realizes_spread():
    ex = sim()
    run(ex.send(order(BUY, "60210.0", "0.002")))
    run(ex.send(order(SELL, "60230.0", "0.002")))
    ex.external_trade(SELL, "60203.4", "0.002")
    ex.external_trade(BUY, "60243.4", "0.002")
    assert ex.position == 0 and ex.entry is None
    fees = (D("60210") + D("60230")) * D("0.002") * D("0.00003")
    assert ex.wallet == D("10000") + D("20") * D("0.002") - fees


def test_reduce_only_rules():
    ex = sim()
    assert run(ex.send(order(SELL, "60203.4", "0.001", tif="IOC", post_only=False,
                             reduce_only=True)))["code"] == "rejected"
    run(ex.send(order(BUY, "60243.4", "0.001", tif="IOC", post_only=False)))
    assert run(ex.send(order(SELL, "60203.4", "0.002", tif="IOC", post_only=False,
                             reduce_only=True)))["code"] == "rejected"
    assert run(ex.send(order(SELL, "60203.4", "0.001", tif="IOC", post_only=False,
                             reduce_only=True)))["ok"]
    assert ex.position == 0


def test_flip_through_zero_sets_new_entry():
    ex = sim()
    run(ex.send(order(BUY, "60243.4", "0.001", tif="IOC", post_only=False)))
    run(ex.send(order(SELL, "60202.4", "0.002", tif="IOC", post_only=False)))
    assert ex.position == D("-0.001") and ex.entry == D("60202.4")


def test_orders_expire():
    ex = sim()
    run(ex.send(order(BUY, "60210.0", "0.001")))
    ex.set_market(NOW + 120_001, "60220", LP_BIDS, LP_ASKS)
    assert not ex.orders


def test_cancel_and_kill_all():
    ex = sim()
    oid = run(ex.send(order(BUY, "60210.0", "0.001")))["order_id"]
    run(ex.send(order(SELL, "60230.0", "0.001")))
    assert run(ex.send({"type": "cancel", "order_id": oid}))["ok"]
    assert not run(ex.send({"type": "cancel", "order_id": oid}))["ok"]
    run(ex.send({"type": "kill_all"}))
    assert not ex.orders


# --- runner ------------------------------------------------------------------

def bot(ex, live=True, cfg=None, path=None):
    return Bot(ex, cfg or Config(), Journal(path), live=live)


def test_dry_run_sends_nothing(tmp_path):
    ex = sim()
    b = bot(ex, live=False, path=str(tmp_path / "j.jsonl"))
    acts = run(b.step())
    assert acts and ex.sent == []
    kinds = [json.loads(line)["kind"] for line in open(tmp_path / "j.jsonl")]
    assert "dry_run" in kinds and "state" in kinds


def test_live_step_places_two_quotes_and_heartbeat(tmp_path):
    ex = sim()
    run(bot(ex, path=str(tmp_path / "j")).step())
    kinds = [a["type"] for a in ex.sent]
    assert kinds.count("place") == 2 and "dead_man_switch" in kinds
    assert len(ex.orders) == 2


def test_second_step_is_idle(tmp_path):
    ex = sim()
    b = bot(ex, path=str(tmp_path / "j"))
    run(b.step())
    n = len(ex.sent)
    run(b.step())
    assert len(ex.sent) == n


def test_blocked_cancels_quotes(tmp_path):
    ex = sim()
    b = bot(ex, path=str(tmp_path / "j"))
    run(b.step())
    ex.admission_open = False
    run(b.step())
    assert not ex.orders


def test_halt_flattens(tmp_path):
    ex = sim()
    b = bot(ex, path=str(tmp_path / "j"), cfg=Config(daily_loss_limit=D("1")))
    run(b.step())
    run(ex.send(order(BUY, "60244.4", "0.002", tif="IOC", post_only=False)))
    ex.set_market(NOW + 1000, "59000", [("58999", "0.010")], [("59001", "0.010")])
    run(b.step())   # halts, kills
    run(b.step())   # flattens
    assert b.guard.halted and ex.position == 0


def test_rate_limit_backs_off(tmp_path):
    ex = sim()

    async def limited(action):
        ex.sent.append(action)
        return {"ok": False, "code": "rate_limited"}
    ex.send = limited
    b = bot(ex, path=str(tmp_path / "j"))
    run(b.step())
    assert b.backoff_until > NOW
    n = len(ex.sent)
    run(b.step())
    assert len(ex.sent) == n  # only the heartbeat would have gone, and it already did


def test_unresolved_recovery_blocks_trading(tmp_path):
    ex = sim()

    async def unresolved():
        return "unresolved"
    ex.recover = unresolved
    assert run(bot(ex, path=str(tmp_path / "j")).step()) == []
    assert ex.sent == []


def test_full_cycle_earns_spread(tmp_path):
    ex = sim()
    b = bot(ex, path=str(tmp_path / "j"))
    run(b.step())
    ex.external_trade(SELL, "60203.4", "0.002")
    run(b.step())
    ex.external_trade(BUY, "60243.4", "0.002")
    run(b.step())
    assert ex.position == 0 and ex.wallet > D("10000")
    assert all(f.role == "maker" for f in ex.fills)


# --- live view parsing ---------------------------------------------------------

VIEW = {"context": {"admission": {"open": True, "reasons": []}}, "view": {
    "observed_at_ms": "1796200000000", "admission": {"open": True, "reasons": []},
    "market": {"tick_size": "0.1", "step_size": "0.001", "bids": [{"price": "1", "quantity": "2"}],
               "asks": [{"price": "3", "quantity": "4"}], "mark_price": "2.000000",
               "mark_observed_at_ms": "1796199999000"},
    "account": {"wallet_balance": "10000.5", "position_quantity": "-0.003",
                "position_entry_price": "60000", "realized_pnl": "0"},
    "orders": [{"order_id": "0x" + "1" * 64, "status": "resting", "side": "BUY", "price": "1",
                "remaining": "0.002", "post_only": True, "reduce_only": False},
               {"order_id": "0x" + "2" * 64, "status": "pending"}],
    "fills": [{"order_id": "0x" + "1" * 64, "side": "BUY", "role": "maker", "price": "1",
               "quantity": "0.001", "fee": "0.000001", "at_ms": "1796199999500"}]}}


def test_state_from_view():
    st, mark_ms = state_from_view(VIEW, now_ms=1)
    assert st.mark == D("2") and mark_ms == 1796199999000 and st.now_ms == 1
    assert st.position == D("-0.003") and st.entry == D("60000") and st.wallet == D("10000.5")
    assert st.orders[1].side is None and st.orders[1].price is None
    assert st.fills[0].role == "maker" and st.admission_open


def test_state_from_view_unfunded_account():
    v = json.loads(json.dumps(VIEW))
    v["view"]["account"] = None
    v["context"] = None
    st, _ = state_from_view(v)
    assert st.position == 0 and st.wallet == 0 and st.entry is None


def test_config_load(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"edge_bps": 0.5, "take_enabled": False, "loop_ms": 1000}))
    c = Config.load(str(p))
    assert c.edge_bps == D("0.5") and c.take_enabled is False and c.loop_ms == 1000
    p.write_text(json.dumps({"nope": 1}))
    with pytest.raises(ValueError):
        Config.load(str(p))


def test_certifi_tls_patch_keeps_verification():
    pytest.importorskip("fairvenue_schema6")
    import ssl
    from fvbot.exchange import use_certifi_tls
    from fairvenue_schema6 import transport
    assert use_certifi_tls()
    ctx = transport.ssl.create_default_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


def test_stop_flattens_then_exits(tmp_path):
    ex = sim()
    b = bot(ex, path=str(tmp_path / "j"), cfg=Config(loop_ms=0))
    run(b.step())
    run(ex.send(order(BUY, "60243.4", "0.001", tif="IOC", post_only=False)))
    b.stopping = True
    run(asyncio.wait_for(b.run(), 5))
    assert ex.position == 0 and not ex.orders


def test_custody_dir_gives_one_db_per_key(tmp_path):
    from fvbot.runner import custody_for
    key = tmp_path / "k.json"
    key.write_text(json.dumps({"delegation": {"material": {"agent_public_key": "0x" + "ab" * 32}}}))
    d = tmp_path / "c"
    d.mkdir()
    path, init = custody_for(str(d), str(key), False)
    assert path.endswith("agent-" + "ab" * 8 + ".sqlite") and init is True
    open(path, "w").close()
    assert custody_for(str(d), str(key), True) == (path, False)  # never re-initialize
    assert custody_for(str(tmp_path / "x.sqlite"), str(key), True) == (str(tmp_path / "x.sqlite"), True)


def test_key_change_stops_bot_cleanly(tmp_path):
    ex = sim()
    b = bot(ex, path=str(tmp_path / "j"), cfg=Config(loop_ms=0))
    b.key_changed = lambda: True
    run(asyncio.wait_for(b.run(), 5))
    kinds = [json.loads(line)["kind"] for line in open(tmp_path / "j")]
    assert "key_changed" in kinds and kinds[-1] == "stopped" and not ex.orders


# --- end of day: flat by 00:00 UTC --------------------------------------------

DAY_END = (NOW // 86_400_000 + 1) * 86_400_000


def _hold_long(ex, b):
    run(b.step())                                             # quotes up
    run(ex.send(order(BUY, "60243.4", "0.001", tif="IOC", post_only=False)))
    assert ex.position == D("0.001")


def test_eod_window_cancels_quotes_and_opens_nothing(tmp_path):
    ex = sim()
    b = bot(ex, path=str(tmp_path / "j"))
    run(b.step())
    assert len(ex.orders) == 2
    ex.set_market(DAY_END - 300_000, "60220", LP_BIDS, LP_ASKS)
    run(b.step())
    assert not ex.orders
    n = len([a for a in ex.sent if a["type"] == "place"])
    run(b.step())
    assert len([a for a in ex.sent if a["type"] == "place"]) == n


def test_eod_closes_position_near_mark(tmp_path):
    ex = sim()
    b = bot(ex, path=str(tmp_path / "j"))
    _hold_long(ex, b)
    ex.set_market(DAY_END - 300_000, "60220", [("60219.0", "0.005")], LP_ASKS)
    for _ in range(3):
        run(b.step())
    assert ex.position == 0 and not ex.orders


def test_eod_waits_for_a_fair_price_then_forces_flat(tmp_path):
    ex = sim()
    b = bot(ex, path=str(tmp_path / "j"))
    _hold_long(ex, b)
    ex.set_market(DAY_END - 300_000, "60220", LP_BIDS, LP_ASKS)  # best bid ~2.8 bp under mark
    for _ in range(3):
        run(b.step())
    assert ex.position == D("0.001")                          # not dumped early
    ex.set_market(DAY_END - 60_000, "60220", LP_BIDS, LP_ASKS)
    for _ in range(2):
        run(b.step())
    assert ex.position == 0


def test_trading_resumes_after_midnight(tmp_path):
    ex = sim()
    b = bot(ex, path=str(tmp_path / "j"))
    ex.set_market(DAY_END - 120_000, "60220", LP_BIDS, LP_ASKS)
    run(b.step())
    assert not ex.orders
    ex.set_market(DAY_END + 1_000, "60220", LP_BIDS, LP_ASKS)
    run(b.step())
    assert len(ex.orders) == 2


def test_eod_disabled_trades_normally(tmp_path):
    ex = sim()
    ex.set_market(DAY_END - 60_000, "60220", LP_BIDS, LP_ASKS)
    run(bot(ex, path=str(tmp_path / "j"), cfg=Config(eod_flat_s=0)).step())
    assert len(ex.orders) == 2


def test_stop_that_cannot_finish_times_out(tmp_path):
    ex = sim()
    b = bot(ex, path=str(tmp_path / "j"), cfg=Config(loop_ms=0, stop_timeout_s=0))

    async def dead_key():
        raise RuntimeError("unavailable")
    ex.read = dead_key                                        # old key: every read fails
    b.key_changed = lambda: True
    run(asyncio.wait_for(b.run(), 30))
    rows = [json.loads(line) for line in open(tmp_path / "j")]
    assert rows[-1]["kind"] == "stopped" and rows[-1].get("timeout") is True
    assert [r["kind"] for r in rows].count("key_changed") == 1


def test_fills_are_journaled_once(tmp_path):
    ex = sim()
    b = bot(ex, path=str(tmp_path / "j"))
    run(b.step())
    run(ex.send(order(BUY, "60243.4", "0.001", tif="IOC", post_only=False)))
    run(b.step())
    run(b.step())
    fills = [json.loads(line) for line in open(tmp_path / "j") if '"fill"' in line]
    assert len(fills) == 1 and fills[0]["role"] == "taker" and fills[0]["qty"] == "0.001"


def test_runner_momentum_over_window(tmp_path):
    b = bot(sim(), path=str(tmp_path / "j"), cfg=Config(momentum_window_ms=15_000))
    assert b.momentum(0, D("60000")) == 0
    assert b.momentum(5_000, D("60006")) == D("1")               # +1 bp vs t=0
    m = b.momentum(20_000, D("60012"))                             # base = t=5s sample (at the horizon)
    assert abs(m - D("1")) < D("0.001")
    assert b.momentum(40_000, D("60012")) == D("0")              # flat for >15 s
    assert b.momentum(41_000, None) == 0


def test_step_pulls_ask_when_mark_jumps_up(tmp_path):
    ex = sim()
    b = bot(ex, path=str(tmp_path / "j"))
    run(b.step())
    assert {o["side"] for o in ex.orders.values()} == {BUY, SELL} if isinstance(ex.orders, dict) else True
    ex.set_market(NOW + 4_000, "60240", LP_BIDS, LP_ASKS)        # +3.3 bp in 4 s
    run(b.step())
    sides = [o.side for o in run(ex.read())[0].open_orders]
    assert SELL not in sides and BUY in sides
