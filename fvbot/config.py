"""Strategy and risk settings. Every value is overridable from a JSON file."""
from __future__ import annotations

import json
from dataclasses import dataclass, fields, replace
from decimal import Decimal


@dataclass(frozen=True)
class Config:
    quote_size: Decimal = Decimal("0.002")       # BTC per quote
    max_position: Decimal = Decimal("0.010")     # |BTC| cap before a side stops quoting
    edge_bps: Decimal = Decimal("1.0")           # min distance of a quote from fair value
    skew_bps: Decimal = Decimal("3.0")           # fair shift at full inventory
    requote_ticks: int = 5                       # move a quote only when off by more
    order_lifetime_ms: int = 120_000             # short GTC so stale quotes self-expire
    take_edge_bps: Decimal = Decimal("2.0")      # take a book level this far through mark
    take_enabled: bool = True
    quote_enabled: bool = True                   # resting maker quotes; off = takes and unwinds only
    unwind_enabled: bool = True
    unwind_bps: Decimal = Decimal("1.0")        # pay at most this past mark to go flat
    max_mark_age_ms: int = 120_000               # stop quoting on a stale oracle
    max_clock_skew_ms: int = 15_000              # local vs server clock
    daily_loss_limit: Decimal = Decimal("25")    # USDC; flatten and stop for the day
    heartbeat_ms: int = 60_000                   # dead man's switch refresh
    heartbeat_grace_ms: int = 90_000             # switch fires this long after last beat
    loop_ms: int = 2_000
    momentum_window_ms: int = 15_000             # look-back for the mark move
    momentum_guard_bps: Decimal = Decimal("2.0") # pull the quote the mark is moving toward; 0 = off
    eod_flat_s: int = 600                       # last N s of each UTC day: no new risk, work to flat
    eod_force_s: int = 180                       # last N s: flatten through the book if still holding
    stop_timeout_s: int = 120                    # exit a stop that cannot finish (e.g. dead key)
    fee_mode: str = ""                           # "PNL" or "FIXED" to switch once flat; "" leaves it
    churn_enabled: bool = False                  # spend day profit on extra taker volume
    churn_size: Decimal = Decimal("0.001")       # BTC per churn round trip
    churn_keep_frac: Decimal = Decimal("0.5")    # never give back more than this share of peak day PnL
    churn_reserve: Decimal = Decimal("0.10")     # USDC of day PnL always kept
    churn_interval_ms: int = 10_000              # at most one round trip per interval
    churn_max_spread_bps: Decimal = Decimal("10")  # skip when the book is wide

    @classmethod
    def load(cls, path: str | None) -> "Config":
        cfg = cls()
        if not path:
            return cfg
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        known = {f.name: f for f in fields(cls)}
        unknown = set(raw) - set(known)
        if unknown:
            raise ValueError(f"unknown config keys: {sorted(unknown)}")
        coerced = {}
        for k, v in raw.items():
            default = getattr(cfg, k)
            if isinstance(default, bool):
                coerced[k] = bool(v)
            elif isinstance(default, str):
                coerced[k] = str(v)
            elif isinstance(default, Decimal):
                coerced[k] = Decimal(str(v))
            else:
                coerced[k] = int(v)
        return replace(cfg, **coerced)
