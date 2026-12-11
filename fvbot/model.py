"""Plain data types shared by the strategy, the risk layer and the exchanges.

All money and size values are Decimal; nothing here touches the network.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

BUY, SELL = "BUY", "SELL"
OPEN_STATUSES = ("pending", "resting", "partially_filled")


@dataclass(frozen=True)
class Level:
    price: Decimal
    quantity: Decimal


@dataclass(frozen=True)
class Order:
    order_id: str
    side: str | None          # None while FairLag hides a pending order
    price: Decimal | None
    remaining: Decimal | None
    status: str
    reduce_only: bool = False
    post_only: bool = False


@dataclass(frozen=True)
class Fill:
    order_id: str
    side: str
    role: str                 # "maker" | "taker"
    price: Decimal
    quantity: Decimal
    fee: Decimal
    at_ms: int


@dataclass
class State:
    """One read of the market and the account."""
    now_ms: int
    mark: Decimal | None
    bids: list[Level]
    asks: list[Level]
    tick: Decimal
    step: Decimal
    position: Decimal = Decimal(0)
    entry: Decimal | None = None
    wallet: Decimal = Decimal(0)
    orders: list[Order] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    admission_open: bool = True
    admission_reasons: tuple[str, ...] = ()
    clock_skew_ms: int = 0    # local clock minus server time
    fee_mode: int | None = None   # 0 FIXED, 1 PNL (signed context)
    settings_enabled: bool | None = None
    momentum_bps: Decimal = Decimal(0)   # mark change over the recent window, set by the runner

    @property
    def open_orders(self) -> list[Order]:
        return [o for o in self.orders if o.status in OPEN_STATUSES]

    @property
    def equity(self) -> Decimal:
        unreal = Decimal(0)
        if self.position and self.entry is not None and self.mark is not None:
            unreal = self.position * (self.mark - self.entry)
        return self.wallet + unreal


@dataclass(frozen=True)
class Place:
    side: str
    price: Decimal
    quantity: Decimal
    tif: str = "GTC"          # GTC rests (maker); IOC takes
    post_only: bool = True
    reduce_only: bool = False
    reason: str = ""

    def to_action(self) -> dict:
        return {"type": "place", "order": {
            "symbol": "BTCUSDC", "side": self.side, "order_type": "LIMIT",
            "time_in_force": self.tif, "price": str(self.price),
            "quantity": str(self.quantity), "reduce_only": self.reduce_only,
            "post_only": self.post_only}}


@dataclass(frozen=True)
class Cancel:
    order_id: str
    reason: str = ""

    def to_action(self) -> dict:
        return {"type": "cancel", "order_id": self.order_id}


@dataclass(frozen=True)
class FeeMode:
    mode: str                 # "FIXED" | "PNL"
    reason: str = ""

    def to_action(self) -> dict:
        return {"type": "fee_mode", "mode": self.mode}


@dataclass(frozen=True)
class KillAll:
    reason: str = ""

    def to_action(self) -> dict:
        return {"type": "kill_all"}


def floor_to(value: Decimal, grid: Decimal) -> Decimal:
    return (value / grid).to_integral_value(rounding=ROUND_FLOOR) * grid


def ceil_to(value: Decimal, grid: Decimal) -> Decimal:
    return (value / grid).to_integral_value(rounding=ROUND_CEILING) * grid
