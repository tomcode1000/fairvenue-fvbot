"""Turning profit into volume, and the fee-mode switch.

The volume prizes go to the most volume among accounts whose day is
profitable (PnL > 0, Sharpe > 1). A round trip against the house LP costs
the spread (plus fees in FIXED mode). So once the day is up, the bot can
spend part of that profit on extra taker round trips and still finish the
day positive. ``churn`` decides when; it never spends more than
``1 - churn_keep_frac`` of the day's peak profit, and always keeps
``churn_reserve``.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .config import Config
from .model import BUY, SELL, FeeMode, KillAll, Place, State
from .strategy import BPS, clear_self_cross, others_book

FEE_CODES = {"FIXED": 0, "PNL": 1}
TAKER_FIXED = Decimal("0.00012")


def fee_switch(state: State, cfg: Config) -> list:
    """Move to the configured fee mode. Only possible flat with no orders."""
    want = FEE_CODES.get(cfg.fee_mode)
    if want is None or state.fee_mode is None or state.fee_mode == want:
        return []
    if state.settings_enabled is False or state.position != 0:
        return []
    if state.open_orders:
        return [KillAll(reason="fee_mode")]
    return [FeeMode(cfg.fee_mode, reason="fee_mode")]


def round_trip_cost(state: State, qty: Decimal) -> Decimal | None:
    """Cost of buying the best other ask and selling the best other bid."""
    bids = others_book(state.bids, state.open_orders, BUY)
    asks = others_book(state.asks, state.open_orders, SELL)
    if not bids or not asks:
        return None
    ask, bid = asks[0], bids[0]
    if ask.quantity < qty or bid.quantity < qty:
        return None
    cost = (ask.price - bid.price) * qty
    if state.fee_mode != 1:                      # FIXED pays taker fee on both legs
        cost += (ask.price + bid.price) * qty * TAKER_FIXED
    return cost


@dataclass
class Churn:
    """Spends day profit on taker round trips, at a bounded rate."""
    cfg: Config
    last_ms: int = 0
    spent_today: Decimal = Decimal(0)
    day: int | None = None
    count: int = 0

    def plan(self, state: State, day_pnl: Decimal, peak_pnl: Decimal) -> list:
        cfg = self.cfg
        day = state.now_ms // 86_400_000
        if day != self.day:
            self.day, self.spent_today, self.count = day, Decimal(0), 0
        if (not cfg.churn_enabled or state.position != 0 or state.mark is None
                or state.now_ms - self.last_ms < cfg.churn_interval_ms):
            return []
        qty = cfg.churn_size
        cost = round_trip_cost(state, qty)
        if cost is None:
            return []
        bids = others_book(state.bids, state.open_orders, BUY)
        asks = others_book(state.asks, state.open_orders, SELL)
        spread_bps = (asks[0].price - bids[0].price) / state.mark / BPS
        if spread_bps > cfg.churn_max_spread_bps:
            return []
        floor = max(cfg.churn_reserve, peak_pnl * cfg.churn_keep_frac)
        if day_pnl - cost < floor:
            return []
        self.last_ms = state.now_ms
        self.spent_today += cost
        self.count += 1
        legs = [Place(BUY, asks[0].price, qty, tif="IOC", post_only=False, reason="churn"),
                Place(SELL, bids[0].price, qty, tif="IOC", post_only=False, reduce_only=True,
                      reason="churn")]
        return clear_self_cross(legs, state)
