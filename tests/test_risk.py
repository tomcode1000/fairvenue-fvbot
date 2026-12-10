from decimal import Decimal as D

from fvbot.config import Config
from fvbot.model import BUY, SELL, KillAll, Order, Place
from fvbot.risk import DayGuard, blockers, filter_actions, flatten

from helpers import quote, state

CFG = Config()
DAY = 86_400_000


def test_guard_sets_start_equity_on_first_read():
    g = DayGuard(CFG)
    g.update(state())
    assert g.start_equity == D("10000") and not g.halted


def test_guard_halts_after_loss_limit():
    g = DayGuard(CFG)
    g.update(state())
    g.update(state(wallet="9975"))
    assert g.halted and g.notes


def test_guard_counts_unrealized_loss():
    g = DayGuard(CFG)
    g.update(state())
    g.update(state(position="0.010", entry="62800", mark="60220"))  # -25.8 unrealized
    assert g.halted


def test_guard_not_halted_on_small_loss():
    g = DayGuard(CFG)
    g.update(state())
    g.update(state(wallet="9990"))
    assert not g.halted


def test_guard_resets_on_new_utc_day():
    g = DayGuard(CFG)
    s0 = state()
    g.update(s0)
    g.update(state(wallet="9900"))
    assert g.halted
    g.update(state(wallet="9900", now_ms=s0.now_ms + DAY))
    assert not g.halted and g.start_equity == D("9900")


def test_day_pnl():
    g = DayGuard(CFG)
    g.update(state())
    assert g.day_pnl(state(wallet="10003.5")) == D("3.5")


def test_blockers():
    assert blockers(state(), CFG) == []
    assert blockers(state(mark=None), CFG) == ["no_mark"]
    assert blockers(state(admission=False, reasons=["funding_owed"]), CFG) == [
        "admission:funding_owed"]
    s = state()
    assert blockers(s, CFG, mark_ms=s.now_ms - CFG.max_mark_age_ms - 1) == ["stale_mark"]
    assert blockers(s, CFG, mark_ms=s.now_ms - 1000) == []


def test_flatten_kills_orders_first():
    s = state(position="0.003", orders=[quote("0x1", BUY, "60200")])
    assert flatten(s) == [KillAll(reason="flatten")]


def test_flatten_long_sells_reduce_only_through_book():
    acts = flatten(state(position="0.003"))
    assert len(acts) == 1
    a = acts[0]
    assert a.side == SELL and a.reduce_only and a.tif == "IOC"
    assert a.quantity == D("0.003") and a.price == D("60201.4")


def test_flatten_short_buys():
    a = flatten(state(position="-0.002"))[0]
    assert a.side == BUY and a.quantity == D("0.002") and a.price == D("60244.4")


def test_flatten_clips_to_book_depth():
    a = flatten(state(position="0.010"))[0]
    assert a.quantity == D("0.003")


def test_flatten_flat_is_noop():
    assert flatten(state()) == []


def test_flatten_empty_book_is_noop():
    assert flatten(state(position="0.002", bids=[])) == []


def test_filter_clips_order_to_cap():
    s = state(position="0.009")
    a = Place(BUY, D("60200"), D("0.002"))
    assert [p.quantity for p in filter_actions([a], s, CFG)] == [D("0.001")]


def test_filter_drops_order_at_cap():
    assert filter_actions([Place(BUY, D("60200"), D("0.001"))], state(position="0.010"), CFG) == []


def test_filter_counts_resting_orders():
    s = state(position="0.006", orders=[quote("0x1", BUY, "60200", "0.003")])
    assert [p.quantity for p in filter_actions([Place(BUY, D("60200"), D("0.002"))], s, CFG)] == [
        D("0.001")]
    s = state(position="0.007", orders=[quote("0x1", BUY, "60200", "0.003")])
    assert filter_actions([Place(BUY, D("60200"), D("0.001"))], s, CFG) == []


def test_filter_allows_reducing_side():
    s = state(position="0.010")
    a = Place(SELL, D("60250"), D("0.002"))
    assert filter_actions([a], s, CFG) == [a]


def test_filter_always_allows_reduce_only():
    s = state(position="0.010")
    a = Place(SELL, D("60250"), D("0.010"), tif="IOC", post_only=False, reduce_only=True)
    assert filter_actions([a], s, CFG) == [a]


def test_filter_passes_cancels():
    from fvbot.model import Cancel
    c = Cancel("0x1")
    assert filter_actions([c], state(position="0.5"), CFG) == [c]


def test_equity_marks_position_to_oracle():
    s = state(position="0.002", entry="60000", mark="60220")
    assert s.equity == D("10000") + D("0.002") * D("220")


def test_open_orders_excludes_terminal():
    s = state(orders=[Order("0x1", BUY, D("1"), D("0.001"), "filled"),
                      Order("0x2", BUY, D("1"), D("0.001"), "resting")])
    assert [o.order_id for o in s.open_orders] == ["0x2"]


def test_clock_skew_blocks_trading():
    s = state()
    s.clock_skew_ms = 85_000
    assert blockers(s, CFG) == ["clock_skew:85000ms"]
    s.clock_skew_ms = -2_000
    assert blockers(s, CFG) == []


def test_end_of_day_window_bounds():
    from fvbot.risk import end_of_day, seconds_to_day_end
    from fvbot.config import Config
    day_end = 1_796_256_000_000
    assert seconds_to_day_end(day_end - 1000) == 1
    assert seconds_to_day_end(day_end) == 86_400               # midnight starts a new day
    cfg = Config()
    assert end_of_day(state(now_ms=day_end - 601_000), cfg) is None
    assert end_of_day(state(now_ms=day_end - 599_000), cfg) == []      # flat, nothing open
    assert end_of_day(state(now_ms=day_end + 1), cfg) is None
