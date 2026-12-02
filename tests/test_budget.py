import asyncio
from dataclasses import replace
from decimal import Decimal as D

from fvbot.budget import Churn, fee_switch, round_trip_cost
from fvbot.config import Config
from fvbot.exchange import SimExchange
from fvbot.model import BUY, SELL, Cancel, FeeMode, KillAll, Place
from fvbot.risk import DayGuard
from fvbot.runner import Bot, Journal

from helpers import LP_ASKS, LP_BIDS, quote, state

ON = replace(Config(), churn_enabled=True)


# --- fee mode ---------------------------------------------------------------

def test_fee_switch_noop_without_config_or_when_already_set():
    s = state()
    s.fee_mode = 0
    assert fee_switch(s, Config()) == []
    s.fee_mode = 1
    assert fee_switch(s, replace(Config(), fee_mode="PNL")) == []


def test_fee_switch_sends_command_when_flat_and_idle():
    s = state()
    s.fee_mode = 0
    assert fee_switch(s, replace(Config(), fee_mode="PNL")) == [FeeMode("PNL", reason="fee_mode")]


def test_fee_switch_kills_orders_first():
    s = state(orders=[quote("0x1", BUY, "60200")])
    s.fee_mode = 0
    assert fee_switch(s, replace(Config(), fee_mode="PNL")) == [KillAll(reason="fee_mode")]


def test_fee_switch_waits_while_in_position_or_closed():
    s = state(position="0.001")
    s.fee_mode = 0
    assert fee_switch(s, replace(Config(), fee_mode="PNL")) == []
    s = state()
    s.fee_mode, s.settings_enabled = 0, False
    assert fee_switch(s, replace(Config(), fee_mode="PNL")) == []


def test_fee_switch_unknown_context_does_nothing():
    assert fee_switch(state(), replace(Config(), fee_mode="PNL")) == []


# --- cost ---------------------------------------------------------------------

def test_round_trip_cost_pnl_mode_is_spread_only():
    s = state()
    s.fee_mode = 1
    assert round_trip_cost(s, D("0.001")) == D("40.0") * D("0.001")


def test_round_trip_cost_fixed_mode_adds_taker_fees():
    s = state()
    s.fee_mode = 0
    fees = (D("60243.4") + D("60203.4")) * D("0.001") * D("0.00012")
    assert round_trip_cost(s, D("0.001")) == D("0.04") + fees


def test_round_trip_cost_needs_depth():
    s = state()
    assert round_trip_cost(s, D("0.002")) is None
    assert round_trip_cost(state(bids=[]), D("0.001")) is None


# --- churn --------------------------------------------------------------------

def test_no_churn_without_profit():
    s = state()
    s.fee_mode = 1
    assert Churn(ON).plan(s, D("0"), D("0")) == []


def test_no_churn_when_disabled():
    s = state()
    s.fee_mode = 1
    assert Churn(Config()).plan(s, D("5"), D("5")) == []


def test_churn_spends_profit_with_two_ioc_legs():
    s = state()
    s.fee_mode = 1
    acts = Churn(ON).plan(s, D("1.0"), D("1.0"))
    places = [a for a in acts if isinstance(a, Place)]
    assert [(p.side, p.tif, p.reduce_only) for p in places] == [
        (BUY, "IOC", False), (SELL, "IOC", True)]
    assert places[0].price == D("60243.4") and places[1].price == D("60203.4")


def test_churn_keeps_half_of_peak():
    s = state()
    s.fee_mode = 1
    c = Churn(ON)
    # cost 0.04; peak 1.0 -> floor 0.5; pnl 0.53 - 0.04 < 0.5
    assert c.plan(s, D("0.53"), D("1.0")) == []
    assert c.plan(s, D("0.60"), D("1.0")) != []


def test_churn_keeps_reserve():
    s = state()
    s.fee_mode = 1
    assert Churn(ON).plan(s, D("0.12"), D("0.12")) == []   # 0.12 - 0.04 < 0.10


def test_churn_rate_limited():
    s = state()
    s.fee_mode = 1
    c = Churn(ON)
    assert c.plan(s, D("5"), D("5"))
    assert c.plan(s, D("5"), D("5")) == []
    s2 = state(now_ms=s.now_ms + ON.churn_interval_ms)
    s2.fee_mode = 1
    assert c.plan(s2, D("5"), D("5"))
    assert c.count == 2 and c.spent_today == D("0.08")


def test_churn_only_when_flat():
    s = state(position="0.001")
    s.fee_mode = 1
    assert Churn(ON).plan(s, D("5"), D("5")) == []


def test_churn_skips_wide_book():
    s = state(bids=[("60000", "0.001")], asks=[("60300", "0.001")])
    s.fee_mode = 1
    assert Churn(ON).plan(s, D("50"), D("50")) == []


def test_churn_cancels_own_quotes_in_the_way():
    s = state(orders=[quote("0xb", BUY, "60203.5", "0.002"), quote("0xa", SELL, "60243.3", "0.002")],
              bids=[("60203.5", "0.002"), *LP_BIDS], asks=[("60243.3", "0.002"), *LP_ASKS])
    s.fee_mode = 1
    acts = Churn(ON).plan(s, D("5"), D("5"))
    assert Cancel("0xa", reason="self_cross") in acts and Cancel("0xb", reason="self_cross") in acts


def test_churn_counter_resets_each_day():
    s = state()
    s.fee_mode = 1
    c = Churn(ON)
    c.plan(s, D("5"), D("5"))
    s2 = state(now_ms=s.now_ms + 86_400_000)
    s2.fee_mode = 1
    c.plan(s2, D("5"), D("5"))
    assert c.count == 1


# --- day state persistence ----------------------------------------------------

def test_day_guard_survives_restart(tmp_path):
    p = str(tmp_path / "day.json")
    g = DayGuard(Config(), path=p)
    g.update(state(wallet="1000"))
    g.update(state(wallet="1003"))
    assert g.peak_pnl == D("3")
    g2 = DayGuard(Config(), path=p)          # restart mid-day
    g2.update(state(wallet="1001"))
    assert g2.start_equity == D("1000") and g2.day_pnl(state(wallet="1001")) == D("1")
    assert g2.peak_pnl == D("3")


def test_day_guard_new_day_ignores_old_file(tmp_path):
    p = str(tmp_path / "day.json")
    g = DayGuard(Config(), path=p)
    s = state(wallet="1000")
    g.update(s)
    g2 = DayGuard(Config(), path=p)
    g2.update(state(wallet="900", now_ms=s.now_ms + 86_400_000))
    assert g2.start_equity == D("900") and g2.peak_pnl == 0


def test_day_guard_corrupt_file_starts_fresh(tmp_path):
    p = tmp_path / "day.json"
    p.write_text("{nope")
    g = DayGuard(Config(), path=str(p))
    g.update(state(wallet="1000"))
    assert g.start_equity == D("1000")


# --- end to end on the simulator -------------------------------------------------

def test_bot_switches_fee_mode_then_churns_profit(tmp_path):
    ex = SimExchange()
    ex.set_market(1_796_200_000_000, "60220", LP_BIDS, LP_ASKS)
    cfg = replace(Config(), fee_mode="PNL", churn_enabled=True, churn_reserve=D("0.01"))
    b = Bot(ex, cfg, Journal(str(tmp_path / "j")), live=True)
    asyncio.run(b.step())                   # switch fee mode
    assert ex.fee_mode == 1
    ex.wallet += D("1")                      # a profitable stretch
    asyncio.run(b.step())                   # quotes
    ex.set_market(1_796_200_020_000, "60220", LP_BIDS, LP_ASKS)
    asyncio.run(b.step())                   # idle -> churn
    churns = [a for a in ex.sent if a.get("order", {}).get("time_in_force") == "IOC"]
    assert len(churns) == 2 and ex.position == 0
    assert b.guard.day_pnl(ex.state()) > 0
