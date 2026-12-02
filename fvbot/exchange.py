"""Exchange adapters: the live TS2 testnet client and an in-memory simulator.

Both expose the same async surface: ``read() -> (State, mark_ms)`` and
``send(action) -> dict``. The runner never knows which one it has.
"""
from __future__ import annotations

import time
from decimal import Decimal
from typing import Any

from .model import BUY, SELL, Fill, Level, Order, Place, State


def use_certifi_tls() -> bool:
    """Verify the API's TLS chain against certifi instead of the OS store.

    On some Windows machines the OS store holds an expired ISRG cross-sign
    that OpenSSL picks first, so every request fails with "certificate has
    expired" although the server's chain (Let's Encrypt YE1 -> Root YE) is
    valid. Verification stays fully on; only the trust bundle changes.
    """
    try:
        import ssl

        import certifi
        from fairvenue_schema6 import transport
    except ImportError:
        return False
    bundle = certifi.where()

    class _SSL:
        def __getattr__(self, name):
            return getattr(ssl, name)

        @staticmethod
        def create_default_context(*a, **k):
            k.setdefault("cafile", bundle)
            return ssl.create_default_context(*a, **k)

    transport.ssl = _SSL()
    return True


def _lv(rows) -> list[Level]:
    return [Level(Decimal(r["price"]), Decimal(r["quantity"])) for r in rows]


def state_from_view(view: dict, now_ms: int | None = None) -> tuple[State, int | None]:
    """Build a State from ``NativeTestnetClient.account()``'s strict view."""
    v = view["view"]
    m = v["market"]
    acct = v["account"] or {}
    ctx = view.get("context") or {}
    adm = ctx.get("admission") or v.get("admission") or {"open": False, "reasons": ["unknown"]}
    orders = [Order(order_id=o["order_id"], side=o.get("side"),
                    price=Decimal(o["price"]) if o.get("price") is not None else None,
                    remaining=Decimal(o["remaining"]) if o.get("remaining") is not None else None,
                    status=o["status"], reduce_only=bool(o.get("reduce_only", False)),
                    post_only=bool(o.get("post_only", False)))
              for o in v["orders"]]
    fills = [Fill(order_id=f["order_id"], side=f["side"], role=f["role"],
                  price=Decimal(f["price"]), quantity=Decimal(f["quantity"]),
                  fee=Decimal(f["fee"]), at_ms=int(f["at_ms"])) for f in v["fills"]]
    mark_ms = int(m["mark_observed_at_ms"]) if m.get("mark_observed_at_ms") else None
    st = State(
        now_ms=now_ms if now_ms is not None else int(v["observed_at_ms"]),
        mark=Decimal(m["mark_price"]) if m.get("mark_price") is not None else None,
        bids=_lv(m["bids"]), asks=_lv(m["asks"]),
        tick=Decimal(m["tick_size"]), step=Decimal(m["step_size"]),
        position=Decimal(acct.get("position_quantity") or 0),
        entry=Decimal(acct["position_entry_price"]) if acct.get("position_entry_price") else None,
        wallet=Decimal(acct.get("wallet_balance") or 0),
        orders=orders, fills=fills,
        admission_open=bool(adm.get("open")), admission_reasons=tuple(adm.get("reasons") or ()),
        fee_mode=ctx.get("fee_mode"), settings_enabled=ctx.get("account_settings_enabled"))
    return st, mark_ms


class LiveExchange:
    """Thin wrapper over ``fairvenue_schema6.NativeTestnetClient``.

    Recovery follows the SDK contract: an unknown outcome is resolved only
    by ``recover_original()``; we never resend or invent a replacement.
    """

    def __init__(self, client: Any, lifetime_ms: int):
        self.client = client
        self.lifetime_ms = lifetime_ms

    @classmethod
    def open(cls, key_path: str, installation_path: str, custody_path: str,
             initialize: bool, lifetime_ms: int) -> "LiveExchange":
        from fairvenue_schema6 import NativeTestnetClient, load_native_testnet_installation
        use_certifi_tls()
        installed = load_native_testnet_installation(
            installation_path,
            expected_sha256="ba25da81e3ebc9f6679a184993dbc4a64fd089684f54e174e8ad654b725232d4")
        client = NativeTestnetClient.from_credentials(
            key_path, policy=installed.policy, approved_api_url=installed.api_url,
            custody_path=custody_path, initialize=initialize)
        return cls(client, lifetime_ms)

    async def read(self) -> tuple[State, int | None]:
        """State stamped with server time, so mark age and day boundaries
        follow the venue's clock, not this machine's."""
        view = await self.client.account()
        st, mark_ms = state_from_view(view)
        st.clock_skew_ms = int(time.time() * 1000) - st.now_ms
        return st, mark_ms

    async def recover(self) -> str:
        """Resolve a retained original. Returns the terminal status or 'unresolved'."""
        if not self.client.has_pending_request():
            return "none"
        r = await self.client.recover_original()
        return r["status"]

    async def send(self, action: dict) -> dict:
        from fairvenue_schema6 import AgentError
        kind = action["type"]
        one_shot = kind in ("kill_all", "cancel", "dead_man_switch", "fee_mode") or (
            kind == "place" and action["order"]["time_in_force"] != "GTC")
        lifetime = 30_000 if one_shot else self.lifetime_ms
        try:
            if kind == "dead_man_switch":
                snap = await self.client.snapshot()
                res = await self.client.run({"nonce": snap["next_nonce"],
                                             "expiresAtMs": action["deadline_ms"],
                                             "action": action})
            else:
                res = await self.client.submit(action, lifetime_ms=lifetime)
            ack = res.get("ack", {})
            return {"ok": True, "order_id": ack.get("order_id"),
                    "recovery": res.get("recovery", {}).get("status")}
        except AgentError as e:
            return {"ok": False, "code": e.code}

    def close(self) -> None:
        self.client.close()


class SimExchange:
    """Deterministic in-memory venue for tests and replay backtests.

    Book levels belong to "others". Our resting orders fill when the feed
    reports another trader's trade through our price (we are ahead of the LP
    in the queue because we sit inside it). Takes fill against book levels.
    """

    def __init__(self, tick="0.1", step="0.001", wallet="10000",
                 maker_fee="0.00003", taker_fee="0.00012"):
        self.tick, self.step = Decimal(tick), Decimal(step)
        self.wallet = Decimal(wallet)
        self.maker_fee, self.taker_fee = Decimal(maker_fee), Decimal(taker_fee)
        self.position = Decimal(0)
        self.entry: Decimal | None = None
        self.mark: Decimal | None = None
        self.mark_ms: int | None = None
        self.bids: list[Level] = []
        self.asks: list[Level] = []
        self.now_ms = 0
        self.orders: dict[str, dict] = {}
        self.fills: list[Fill] = []
        self.sent: list[dict] = []
        self._n = 0
        self.admission_open = True
        self.fee_mode = 0

    # --- feed -----------------------------------------------------------
    def set_market(self, now_ms: int, mark, bids, asks, mark_ms: int | None = None):
        self.now_ms = now_ms
        self.mark = Decimal(str(mark)) if mark is not None else None
        self.mark_ms = now_ms if mark_ms is None else mark_ms
        self.bids = [Level(Decimal(str(p)), Decimal(str(q))) for p, q in bids]
        self.asks = [Level(Decimal(str(p)), Decimal(str(q))) for p, q in asks]
        for oid, o in list(self.orders.items()):
            if o["expires"] <= now_ms:
                del self.orders[oid]

    def external_trade(self, side: str, price, quantity) -> None:
        """Another trader's taker order. ``side`` is the taker's side."""
        price, left = Decimal(str(price)), Decimal(str(quantity))
        mine = [o for o in self.orders.values()
                if (side == SELL and o["side"] == BUY and o["price"] >= price)
                or (side == BUY and o["side"] == SELL and o["price"] <= price)]
        mine.sort(key=lambda o: -o["price"] if o["side"] == BUY else o["price"])
        for o in mine:
            if left <= 0:
                break
            q = min(left, o["remaining"])
            self._fill(o["id"], o["side"], "maker", o["price"], q)
            o["remaining"] -= q
            left -= q
            if o["remaining"] <= 0:
                del self.orders[o["id"]]

    # --- accounting -----------------------------------------------------
    def _fill(self, oid, side, role, price, qty):
        fee = price * qty * (self.maker_fee if role == "maker" else self.taker_fee)
        signed = qty if side == BUY else -qty
        if self.fee_mode == 1:   # PNL mode: fee only on the profit of a closing fill
            fee = Decimal(0)
            pos = self.position
            if pos and (pos > 0) != (signed > 0) and self.entry is not None:
                closed = min(abs(signed), abs(pos))
                gain = closed * (price - self.entry) * (1 if pos > 0 else -1)
                if gain > 0:
                    fee = gain * (Decimal("0.02") + (Decimal("0.04") if role == "taker" else 0))
        pos, new = self.position, self.position + signed
        if pos == 0 or (pos > 0) == (signed > 0):
            self.entry = price if pos == 0 else (self.entry * abs(pos) + price * qty) / abs(new)
        else:
            closed = min(abs(signed), abs(pos))
            pnl = closed * (price - self.entry) * (1 if pos > 0 else -1)
            self.wallet += pnl
            if abs(signed) > abs(pos):
                self.entry = price
            elif new == 0:
                self.entry = None
        self.position = new
        self.wallet -= fee
        self.fills.append(Fill(oid, side, role, price, qty, fee, self.now_ms))

    def state(self) -> State:
        orders = [Order(o["id"], o["side"], o["price"], o["remaining"], "resting",
                        o["reduce_only"], o["post_only"]) for o in self.orders.values()]
        bids, asks = list(self.bids), list(self.asks)
        for o in self.orders.values():
            book = bids if o["side"] == BUY else asks
            book.append(Level(o["price"], o["remaining"]))
        bids.sort(key=lambda lv: -lv.price)
        asks.sort(key=lambda lv: lv.price)
        return State(now_ms=self.now_ms, mark=self.mark, bids=bids, asks=asks,
                     tick=self.tick, step=self.step, position=self.position,
                     entry=self.entry, wallet=self.wallet, orders=orders,
                     fills=list(self.fills[-64:]), admission_open=self.admission_open,
                     fee_mode=self.fee_mode, settings_enabled=True)

    async def read(self) -> tuple[State, int | None]:
        return self.state(), self.mark_ms

    async def recover(self) -> str:
        return "none"

    async def send(self, action: dict) -> dict:
        self.sent.append(action)
        kind = action["type"]
        if kind == "cancel":
            return {"ok": self.orders.pop(action["order_id"], None) is not None}
        if kind == "kill_all":
            self.orders.clear()
            return {"ok": True}
        if kind == "dead_man_switch":
            return {"ok": True}
        if kind == "fee_mode":
            if self.position != 0 or self.orders:
                return {"ok": False, "code": "rejected"}
            self.fee_mode = 0 if action["mode"] == "FIXED" else 1
            return {"ok": True}
        o = action["order"]
        side, price, qty = o["side"], Decimal(o["price"]), Decimal(o["quantity"])
        if (price / self.tick) % 1 or (qty / self.step) % 1:
            return {"ok": False, "code": "invalid_order"}
        if o["reduce_only"]:
            if self.position == 0 or (side == BUY) == (self.position > 0) or qty > abs(self.position):
                return {"ok": False, "code": "rejected"}
        book = self.asks if side == BUY else self.bids
        crosses = book and (price >= book[0].price if side == BUY else price <= book[0].price)
        self._n += 1
        oid = f"0x{self._n:064x}"
        if o["post_only"] and crosses:
            return {"ok": False, "code": "rejected"}
        if crosses:
            left = qty
            for lv in list(book):
                if left <= 0 or (lv.price > price if side == BUY else lv.price < price):
                    break
                q = min(left, lv.quantity)
                self._fill(oid, side, "taker", lv.price, q)
                left -= q
                idx = book.index(lv)
                if q == lv.quantity:
                    book.pop(idx)
                else:
                    book[idx] = Level(lv.price, lv.quantity - q)
            if o["time_in_force"] != "GTC" or left <= 0:
                return {"ok": True, "order_id": oid}
            qty = left
        elif o["time_in_force"] != "GTC":
            return {"ok": True, "order_id": oid}
        self.orders[oid] = {"id": oid, "side": side, "price": price, "remaining": qty,
                            "reduce_only": o["reduce_only"], "post_only": o["post_only"],
                            "expires": self.now_ms + 120_000}
        return {"ok": True, "order_id": oid}


__all__ = ["LiveExchange", "SimExchange", "state_from_view", "Place"]
