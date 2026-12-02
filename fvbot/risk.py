"""Guards that sit between the strategy and the exchange."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, replace
from decimal import Decimal

from .config import Config
from .model import BUY, SELL, KillAll, Place, State, floor_to


@dataclass
class DayGuard:
    """Tracks start-of-day equity per UTC day and halts after a loss limit."""
    cfg: Config
    day: int | None = None
    start_equity: Decimal | None = None
    halted: bool = False
    notes: list[str] = field(default_factory=list)
    peak_pnl: Decimal = Decimal(0)
    path: str | None = None                      # persists day start across restarts

    def _load(self, day: int) -> bool:
        if not self.path:
            return False
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            return False
        if raw.get("day") != day:
            return False
        self.day, self.start_equity = day, Decimal(raw["start_equity"])
        self.peak_pnl = Decimal(raw.get("peak_pnl", "0"))
        return True

    def _save(self) -> None:
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"day": self.day, "start_equity": str(self.start_equity),
                       "peak_pnl": str(self.peak_pnl)}, f)
        os.replace(tmp, self.path)

    def update(self, state: State) -> None:
        day = state.now_ms // 86_400_000
        if day != self.day and not self._load(day):
            self.day, self.start_equity, self.halted = day, state.equity, False
            self.peak_pnl = Decimal(0)
            self._save()
        pnl = self.day_pnl(state)
        if pnl > self.peak_pnl:
            self.peak_pnl = pnl
            self._save()
        if (self.start_equity is not None
                and state.equity - self.start_equity <= -self.cfg.daily_loss_limit):
            if not self.halted:
                self.notes.append(f"halt: day pnl {state.equity - self.start_equity}")
            self.halted = True

    def day_pnl(self, state: State) -> Decimal:
        return Decimal(0) if self.start_equity is None else state.equity - self.start_equity


def blockers(state: State, cfg: Config, mark_ms: int | None = None) -> list[str]:
    """Reasons not to open new risk right now."""
    out = []
    if state.mark is None:
        out.append("no_mark")
    elif mark_ms is not None and state.now_ms - mark_ms > cfg.max_mark_age_ms:
        out.append("stale_mark")
    if abs(state.clock_skew_ms) > cfg.max_clock_skew_ms:
        # The SDK signs expiries from max(local, server) time; a fast local
        # clock pushes one-shot orders past the server's 60 s cap.
        out.append(f"clock_skew:{state.clock_skew_ms}ms")
    if not state.admission_open:
        out.append("admission:" + ",".join(state.admission_reasons))
    return out


def flatten(state: State) -> list:
    """Cancel everything, then a reduce-only IOC through the book to go flat."""
    if state.open_orders:
        return [KillAll(reason="flatten")]
    q = state.position
    if q == 0:
        return []
    side = SELL if q > 0 else BUY
    book = state.bids if q > 0 else state.asks
    qty, px = Decimal(0), None
    for lv in book:
        qty, px = qty + lv.quantity, lv.price
        if qty >= abs(q):
            break
    qty = floor_to(min(qty, abs(q)), state.step)
    if px is None or qty < state.step:
        return []
    return [Place(side, px, qty, tif="IOC", post_only=False, reduce_only=True,
                  reason="flatten")]


def filter_actions(actions: list, state: State, cfg: Config) -> list:
    """Final check: clip (or drop) any order that could push |position| past
    the cap even if every resting order on that side fills too."""
    out = []
    for a in actions:
        if isinstance(a, Place) and not a.reduce_only:
            sign = 1 if a.side == BUY else -1
            resting = sum((o.remaining or Decimal(0)) for o in state.open_orders
                          if o.side == a.side and not o.reduce_only)
            room = cfg.max_position - sign * state.position - resting
            qty = floor_to(min(a.quantity, room), state.step) if room > 0 else Decimal(0)
            if qty < state.step:
                continue
            if qty != a.quantity:
                a = replace(a, quantity=qty)
        out.append(a)
    return out
