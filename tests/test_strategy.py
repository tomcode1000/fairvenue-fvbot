from dataclasses import replace
from decimal import Decimal as D

import pytest

from fvbot.config import Config
from fvbot.model import BUY, SELL, Cancel, Level, Order, Place
from fvbot.strategy import (decide, fair_value, others_book, reconcile, take_opportunities,
                            target_quotes, unwind)

from helpers import quote, state

CFG = Config()


def test_quotes_sit_one_tick_inside_lp():
    q = target_quotes(state(), CFG)
    assert q[BUY].price == D("60203.5")
    assert q[SELL].price == D("60243.3")


def test_quotes_are_post_only_gtc():
    q = target_quotes(state(), CFG)
    for p in q.values():
        assert p.post_only and p.tif == "GTC" and not p.reduce_only


def test_quotes_never_closer_than_edge_to_fair():
    # LP collapsed to a 1-tick spread around mark: our quote backs off to the edge cap
    s = state(bids=[("60219.9", "0.001")], asks=[("60220.1", "0.001")])
    q = target_quotes(s, CFG)
    edge = D("60220") * CFG.edge_bps / 10000
    assert BUY not in q or q[BUY].price <= D("60220") - edge
    assert SELL not in q or q[SELL].price >= D("60220") + edge


def test_quotes_stay_post_only_when_cap_crosses_book():
    s = state(bids=[("60100", "0.001")], asks=[("60150", "0.001")])  # mark above asks
    q = target_quotes(s, CFG)
    assert q[BUY].price < D("60150")
    assert q[SELL].price > D("60100")


def test_prices_and_sizes_on_grid():
    s = state(mark="60220.0371")
    for p in target_quotes(s, CFG).values():
        assert (p.price / D("0.1")) % 1 == 0
        assert (p.quantity / D("0.001")) % 1 == 0


def test_empty_book_quotes_at_edge():
    q = target_quotes(state(bids=[], asks=[]), CFG)
    assert q[BUY].price < D("60220") < q[SELL].price


def test_no_mark_no_quotes():
    assert target_quotes(state(mark=None), CFG) == {}
    assert decide(state(mark=None), CFG) == []


def test_long_cap_stops_bid():
    q = target_quotes(state(position="0.010"), CFG)
    assert BUY not in q and SELL in q


def test_short_cap_stops_ask():
    q = target_quotes(state(position="-0.010"), CFG)
    assert SELL not in q and BUY in q


def test_bid_size_shrinks_near_cap():
    q = target_quotes(state(position="0.009"), CFG)
    assert q[BUY].quantity == D("0.001")


def test_inventory_skews_fair_down_when_long():
    assert fair_value(state(position="0.005"), CFG) < D("60220")
    assert fair_value(state(position="-0.005"), CFG) > D("60220")
    assert fair_value(state(), CFG) == D("60220")


def test_skew_is_clamped_beyond_cap():
    a = fair_value(state(position="0.010"), CFG)
    b = fair_value(state(position="0.050"), CFG)
    assert a == b


def test_others_book_removes_our_quantity():
    s = state(bids=[("60203.5", "0.002"), ("60203.4", "0.001")])
    mine = [quote("0x1", BUY, "60203.5", "0.002")]
    assert others_book(s.bids, mine, BUY) == [Level(D("60203.4"), D("0.001"))]


def test_we_do_not_pennyjump_ourselves():
    s = state(bids=[("60203.5", "0.002"), *[("60203.4", "0.001")]],
              orders=[quote("0x1", BUY, "60203.5")])
    q = target_quotes(s, CFG)
    assert q[BUY].price == D("60203.5")


def test_reconcile_keeps_quote_within_slack():
    s = state(orders=[quote("0x1", BUY, "60203.3"), quote("0x2", SELL, "60243.3")])
    assert reconcile(s, target_quotes(s, CFG), CFG) == []


def test_reconcile_requotes_when_drifted():
    s = state(orders=[quote("0x1", BUY, "60150.0"), quote("0x2", SELL, "60243.3")])
    acts = reconcile(s, target_quotes(s, CFG), CFG)
    assert Cancel("0x1", reason="requote") in acts
    assert any(isinstance(a, Place) and a.side == BUY for a in acts)


def test_reconcile_cancels_duplicates():
    s = state(orders=[quote("0x1", BUY, "60203.5"), quote("0x3", BUY, "60203.5"),
                      quote("0x2", SELL, "60243.3")])
    acts = reconcile(s, target_quotes(s, CFG), CFG)
    assert acts == [Cancel("0x3", reason="requote")]


def test_reconcile_cancels_side_that_hit_cap():
    s = state(position="0.010", orders=[quote("0x1", BUY, "60203.5"),
                                         quote("0x2", SELL, "60243.3")])
    acts = reconcile(s, target_quotes(s, CFG), CFG)
    assert Cancel("0x1", reason="requote") in acts


def test_reconcile_waits_for_fairlag_hidden_order():
    hidden = Order("0x9", None, None, None, "pending")
    s = state(orders=[hidden])
    assert reconcile(s, target_quotes(s, CFG), CFG) == []


def test_reconcile_ignores_reduce_only_orders():
    ro = Order("0x7", SELL, D("60300"), D("0.001"), "resting", reduce_only=True)
    s = state(position="0.001", orders=[ro])
    acts = reconcile(s, target_quotes(s, CFG), CFG)
    assert not any(isinstance(a, Cancel) and a.order_id == "0x7" for a in acts)


def test_take_stale_ask_below_mark():
    s = state(mark="60300", asks=[("60240", "0.001"), ("60241", "0.001"), ("60299", "0.001")])
    t = take_opportunities(s, CFG)
    assert len(t) == 1 and t[0].side == BUY and t[0].tif == "IOC"
    assert t[0].quantity == D("0.002") and t[0].price == D("60241")


def test_take_stale_bid_above_mark():
    s = state(mark="60100", bids=[("60200", "0.001"), ("60150", "0.001")])
    t = take_opportunities(s, CFG)
    assert [(p.side, p.quantity, p.price) for p in t] == [(SELL, D("0.002"), D("60150"))]


def test_take_respects_position_cap():
    s = state(mark="60300", position="0.009", asks=[("60240", "0.005")])
    t = take_opportunities(s, CFG)
    assert t[0].quantity == D("0.001")


def test_no_take_at_cap():
    s = state(mark="60300", position="0.010", asks=[("60240", "0.005")])
    assert take_opportunities(s, CFG) == []


def test_no_take_inside_edge():
    assert take_opportunities(state(), CFG) == []


def test_take_disabled():
    s = state(mark="60300", asks=[("60240", "0.001")])
    assert take_opportunities(s, replace(CFG, take_enabled=False)) == []


def test_decide_prefers_takes():
    s = state(mark="60300", asks=[("60240", "0.001")])
    acts = decide(s, CFG)
    assert all(a.tif == "IOC" for a in acts)


@pytest.mark.parametrize("mark", ["1000", "60220", "250000"])
def test_quotes_bracket_mark_at_any_price(mark):
    q = target_quotes(state(mark=mark, bids=[], asks=[]), CFG)
    assert q[BUY].price < D(mark) < q[SELL].price


def test_unwind_short_buys_back_near_mark():
    s = state(position="-0.002", asks=[("60221", "0.001"), ("60222", "0.001"), ("60300", "1")])
    u = unwind(s, CFG)
    assert [(p.side, p.quantity, p.price, p.reduce_only) for p in u] == [
        (BUY, D("0.002"), D("60222"), True)]


def test_unwind_long_sells_near_mark():
    s = state(position="0.001", bids=[("60219", "0.005")])
    assert unwind(s, CFG)[0].side == SELL


def test_no_unwind_when_book_far_from_mark():
    assert unwind(state(position="0.002"), CFG) == []  # LP bid 2.7bp under mark


def test_no_unwind_when_flat_or_disabled():
    assert unwind(state(bids=[("60219", "1")]), CFG) == []
    assert unwind(state(position="0.001", bids=[("60219", "1")]),
                  replace(CFG, unwind_enabled=False)) == []


def test_unwind_cancels_own_quote_that_would_self_trade_first():
    # our bid at 60219.5 sits above the LP bid we unwind into
    own = quote("0xb", BUY, "60219.5", "0.002")
    s = state(position="0.002", bids=[("60219.5", "0.002"), ("60219", "0.005")],
              orders=[own, quote("0xs", SELL, "60300", "0.002")])
    acts = decide(s, CFG)
    assert acts[0] == Cancel("0xb", reason="self_cross")
    assert isinstance(acts[1], Place) and acts[1].reduce_only and acts[1].side == SELL
    assert all(not (isinstance(a, Cancel) and a.order_id == "0xs") for a in acts)


def test_take_cancels_own_crossing_ask():
    own = quote("0xa", SELL, "60240", "0.002")
    s = state(mark="60300", asks=[("60240", "0.002"), ("60241", "0.001")], orders=[own])
    acts = decide(s, CFG)
    assert acts[0] == Cancel("0xa", reason="self_cross") and acts[1].tif == "IOC"


# --- momentum guard: pull the quote the mark is running toward -----------------

def _mom(bps, **kw):
    s = state(**kw)
    s.momentum_bps = D(bps)
    return s


def test_rising_mark_pulls_the_ask_keeps_the_bid():
    q = target_quotes(_mom("2.5"), Config())
    assert BUY in q and SELL not in q


def test_falling_mark_pulls_the_bid_keeps_the_ask():
    q = target_quotes(_mom("-2.5"), Config())
    assert SELL in q and BUY not in q


def test_small_moves_keep_both_quotes():
    assert set(target_quotes(_mom("1.9"), Config())) == {BUY, SELL}
    assert set(target_quotes(_mom("-1.9"), Config())) == {BUY, SELL}


def test_guard_off_keeps_both_quotes():
    assert set(target_quotes(_mom("50"), Config(momentum_guard_bps=D("0")))) == {BUY, SELL}


def test_pulled_side_cancels_resting_quote():
    from fvbot.strategy import reconcile
    from fvbot.model import Cancel
    s = _mom("3", orders=[quote("a", SELL, "60242.4"), quote("b", BUY, "60203.5")])
    acts = reconcile(s, target_quotes(s, Config(edge_bps=D("1"))), Config(edge_bps=D("1")))
    assert Cancel("a", reason="requote") in acts
    assert not any(getattr(a, "order_id", None) == "b" for a in acts)


def test_wider_edge_keeps_quotes_at_least_3bp_from_mark():
    cfg = Config(edge_bps=D("3"))
    s = state(bids=[("60219.0", "0.001")], asks=[("60221.0", "0.001")])   # tight book
    q = target_quotes(s, cfg)
    mark = D("60220")
    assert (mark - q[BUY].price) / mark * 10000 >= 3
    assert (q[SELL].price - mark) / mark * 10000 >= 3


def test_quotes_off_cancels_resting_quotes_and_places_none():
    s = state(orders=[quote("a", SELL, "60242.4"), quote("b", BUY, "60204.4")])
    acts = decide(s, Config(quote_enabled=False))
    assert {a.order_id for a in acts if isinstance(a, Cancel)} == {"a", "b"}
    assert not any(isinstance(a, Place) for a in acts)


def test_quotes_off_still_takes_stale_levels():
    s = state(mark="60260")                                   # LP ask 60243.4 sits ~2.8 bp under the mark
    acts = decide(s, Config(quote_enabled=False, take_edge_bps=D("2")))
    assert any(isinstance(a, Place) and a.reason == "take" and a.side == BUY for a in acts)


def test_quotes_off_still_unwinds():
    s = state(position="0.001", bids=[("60219.5", "0.005")])
    acts = decide(s, Config(quote_enabled=False))
    assert any(isinstance(a, Place) and a.reason == "unwind" for a in acts)
