"""Pure quoting logic: State + Config -> list of actions. No I/O.

The idea: the oracle mark is the fair price and the house LP sits a few bps
either side of it. We rest one post-only quote per side, one tick inside the
best other quote but never closer to fair than ``edge_bps``. Takers who come
for volume hit us before the LP, so every fill earns edge (positive PnL) and
counts as maker volume. Inventory skews fair value so the book pulls the
position back to flat, and a hard cap stops the side that would grow it.
Sometimes the LP ladder goes stale against a moving mark; when a level sits
``take_edge_bps`` through the mark we take it, because equity is marked to the
oracle and that trade is a gain at once.
"""
from __future__ import annotations

from decimal import Decimal

from .config import Config
from .model import BUY, SELL, Cancel, Level, Order, Place, State, ceil_to, floor_to

BPS = Decimal("0.0001")


def others_book(levels: list[Level], mine: list[Order], side: str) -> list[Level]:
    """Book levels with our own resting quantity removed."""
    own: dict[Decimal, Decimal] = {}
    for o in mine:
        if o.side == side and o.price is not None and o.remaining:
            own[o.price] = own.get(o.price, Decimal(0)) + o.remaining
    out = []
    for lv in levels:
        q = lv.quantity - own.get(lv.price, Decimal(0))
        if q > 0:
            out.append(Level(lv.price, q))
    return out


def fair_value(state: State, cfg: Config) -> Decimal:
    """Mark shifted against inventory: long -> fair lower -> we sell more readily."""
    assert state.mark is not None
    load = state.position / cfg.max_position if cfg.max_position else Decimal(0)
    load = max(Decimal(-1), min(Decimal(1), load))
    return state.mark * (1 - load * cfg.skew_bps * BPS)


def target_quotes(state: State, cfg: Config) -> dict[str, Place]:
    """The quote we want on each side (a side may be absent)."""
    if state.mark is None:
        return {}
    mine = state.open_orders
    bids = others_book(state.bids, mine, BUY)
    asks = others_book(state.asks, mine, SELL)
    fair = fair_value(state, cfg)
    tick, step = state.tick, state.step
    out: dict[str, Place] = {}
    # A fast mark move toward a quote is when faster takers pick it off: a
    # rising mark makes our ask cheap, a falling mark makes our bid rich.
    # Leave that side empty (reconcile cancels a resting one) until it calms.
    guard = cfg.momentum_guard_bps
    rising = bool(guard) and state.momentum_bps > guard
    falling = bool(guard) and state.momentum_bps < -guard

    room_long = cfg.max_position - state.position
    if room_long >= step and not falling:
        cap = floor_to(fair * (1 - cfg.edge_bps * BPS), tick)
        px = cap if not bids else min(bids[0].price + tick, cap)
        if asks:
            px = min(px, asks[0].price - tick)        # stay post-only
        qty = floor_to(min(cfg.quote_size, room_long), step)
        if qty >= step and px > 0:
            out[BUY] = Place(BUY, px, qty, reason="quote")

    room_short = cfg.max_position + state.position
    if room_short >= step and not rising:
        cap = floor_to(fair * (1 + cfg.edge_bps * BPS), tick)
        cap = cap if cap >= fair * (1 + cfg.edge_bps * BPS) else cap + tick
        px = cap if not asks else max(asks[0].price - tick, cap)
        if bids:
            px = max(px, bids[0].price + tick)
        qty = floor_to(min(cfg.quote_size, room_short), step)
        if qty >= step:
            out[SELL] = Place(SELL, px, qty, reason="quote")
    return out


def _is_quote(o: Order) -> bool:
    return o.side is None or (o.post_only and not o.reduce_only)


def reconcile(state: State, want: dict[str, Place], cfg: Config) -> list:
    """Cancel quotes that drifted, place missing ones. One quote per side."""
    actions: list = []
    by_side: dict[str, list[Order]] = {BUY: [], SELL: []}
    for o in state.open_orders:
        if not _is_quote(o):
            continue
        if o.side is None:
            return []                                 # FairLag-held: wait for it
        by_side[o.side].append(o)
    slack = cfg.requote_ticks * state.tick
    for side in (BUY, SELL):
        target = want.get(side)
        keep = None
        for o in by_side[side]:
            if (keep is None and target is not None and o.price is not None
                    and abs(o.price - target.price) <= slack):
                keep = o
            else:
                actions.append(Cancel(o.order_id, reason="requote"))
        if target is not None and keep is None:
            actions.append(target)
    return actions


def _sweep(levels: list[Level], through, room: Decimal, step: Decimal):
    qty, px = Decimal(0), None
    for lv in levels:
        if not through(lv.price) or qty >= room:
            break
        qty, px = min(qty + lv.quantity, room), lv.price
    return floor_to(qty, step), px


def take_opportunities(state: State, cfg: Config) -> list[Place]:
    """IOC orders against levels that sit through the mark by take_edge_bps."""
    if not cfg.take_enabled or state.mark is None:
        return []
    mine = state.open_orders
    out = []
    buy_limit = state.mark * (1 - cfg.take_edge_bps * BPS)
    qty, px = _sweep(others_book(state.asks, mine, SELL), lambda p: p <= buy_limit,
                     cfg.max_position - state.position, state.step)
    if px is not None and qty >= state.step:
        out.append(Place(BUY, px, qty, tif="IOC", post_only=False, reason="take"))
    sell_limit = state.mark * (1 + cfg.take_edge_bps * BPS)
    qty, px = _sweep(others_book(state.bids, mine, BUY), lambda p: p >= sell_limit,
                     cfg.max_position + state.position, state.step)
    if px is not None and qty >= state.step:
        out.append(Place(SELL, px, qty, tif="IOC", post_only=False, reason="take"))
    return out


def unwind(state: State, cfg: Config) -> list[Place]:
    """Close inventory with a reduce-only IOC once the book is back near the
    mark, so a stale-level take becomes a round trip instead of a directional
    bet. Pays at most ``unwind_bps`` past the mark."""
    if not cfg.unwind_enabled or state.mark is None or state.position == 0:
        return []
    mine = state.open_orders
    q = abs(state.position)
    if state.position > 0:
        limit = state.mark * (1 - cfg.unwind_bps * BPS)
        qty, px = _sweep(others_book(state.bids, mine, BUY), lambda p: p >= limit, q, state.step)
        side = SELL
    else:
        limit = state.mark * (1 + cfg.unwind_bps * BPS)
        qty, px = _sweep(others_book(state.asks, mine, SELL), lambda p: p <= limit, q, state.step)
        side = BUY
    if px is None or qty < state.step:
        return []
    return [Place(side, px, qty, tif="IOC", post_only=False, reduce_only=True, reason="unwind")]


def clear_self_cross(orders: list[Place], state: State) -> list:
    """Self-trade prevention cancels an incoming order whose next match is our
    own resting order. So before an IOC that would reach one of our quotes on
    the other side, cancel those quotes first, then send the IOC."""
    cancels: list = []
    for p in orders:
        for o in state.open_orders:
            if o.side is None or o.side == p.side or o.price is None:
                continue
            if (p.side == SELL and o.price >= p.price) or (p.side == BUY and o.price <= p.price):
                c = Cancel(o.order_id, reason="self_cross")
                if c not in cancels:
                    cancels.append(c)
    return cancels + list(orders)


def decide(state: State, cfg: Config) -> list:
    """Takes first (they are time-sensitive), then unwinds, then quotes."""
    takes = take_opportunities(state, cfg)
    if takes:
        return clear_self_cross(takes, state)
    closes = unwind(state, cfg)
    if closes:
        return clear_self_cross(closes, state)
    want = target_quotes(state, cfg) if cfg.quote_enabled else {}
    return reconcile(state, want, cfg)       # quotes off: cancels any resting quote
