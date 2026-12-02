from decimal import Decimal as D

from fvbot.model import Level, Order, State

LP_BIDS = [("60203.4", "0.001"), ("60202.4", "0.001"), ("60201.4", "0.001")]
LP_ASKS = [("60243.4", "0.001"), ("60244.4", "0.001"), ("60245.4", "0.001")]


def lv(rows):
    return [Level(D(p), D(q)) for p, q in rows]


def state(mark="60220", bids=LP_BIDS, asks=LP_ASKS, position="0", entry=None, wallet="10000",
          orders=(), now_ms=1_796_200_000_000, admission=True, reasons=()):
    return State(now_ms=now_ms, mark=None if mark is None else D(mark), bids=lv(bids),
                 asks=lv(asks), tick=D("0.1"), step=D("0.001"), position=D(position),
                 entry=None if entry is None else D(entry), wallet=D(wallet),
                 orders=list(orders), admission_open=admission, admission_reasons=tuple(reasons))


def quote(oid, side, price, qty="0.002", status="resting"):
    return Order(oid, side, D(price), D(qty), status, reduce_only=False, post_only=True)
