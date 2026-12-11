"""The trading loop. Dry run (no orders) unless --live is given.

    python -m fvbot.runner --key ~/.fairvenue/bot-key.json \
        --installation ~/.fairvenue/installation.json \
        --custody ~/.fairvenue/continuity/original.sqlite [--init] [--live]

Every step is appended to a JSONL journal (no keys, no signatures): reads,
decisions, results and the equity series that the scoring math needs.
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import signal
import time
from decimal import Decimal

from .config import Config
from .metrics import DAY_MS, day_report
from .budget import Churn, fee_switch
from .model import Cancel, FeeMode, KillAll, Place
from .risk import DayGuard, blockers, end_of_day, filter_actions, flatten
from .strategy import decide


class Journal:
    def __init__(self, path: str | None):
        self.path = path
        if path:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)

    def write(self, kind: str, **data) -> None:
        row = {"t": int(time.time() * 1000), "kind": kind, **data}
        line = json.dumps(row, default=str)
        if self.path:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        else:
            print(line)


def describe(a) -> dict:
    if isinstance(a, Place):
        return {"op": "place", "side": a.side, "price": str(a.price), "qty": str(a.quantity),
                "tif": a.tif, "reduce_only": a.reduce_only, "why": a.reason}
    if isinstance(a, Cancel):
        return {"op": "cancel", "id": a.order_id, "why": a.reason}
    if isinstance(a, KillAll):
        return {"op": "kill_all", "why": a.reason}
    if isinstance(a, FeeMode):
        return {"op": "fee_mode", "mode": a.mode, "why": a.reason}
    return {"op": "?"}


class Bot:
    def __init__(self, exchange, cfg: Config, journal: Journal, live: bool,
                 day_path: str | None = None):
        self.ex, self.cfg, self.journal, self.live = exchange, cfg, journal, live
        self.guard = DayGuard(cfg, path=day_path)
        self.churn = Churn(cfg)
        self.last_beat = 0
        self.equity: list[tuple[int, Decimal]] = []
        self.backoff_until = 0
        self.stopping = False
        self.stop_since: float | None = None        # set when a stop is first seen
        self.seen_fills: set = set()
        self.marks: collections.deque = collections.deque()
        self.key_changed = None                       # callable -> bool, set by main()

    def momentum(self, now_ms: int, mark) -> Decimal:
        """Mark change in bps over the last momentum_window_ms (0 without history)."""
        if mark is None:
            return Decimal(0)
        self.marks.append((now_ms, mark))
        horizon = now_ms - self.cfg.momentum_window_ms
        while len(self.marks) > 1 and self.marks[1][0] <= horizon:
            self.marks.popleft()                     # keep one sample at or before the horizon
        old = self.marks[0][1]
        return (mark - old) / old * 10_000 if old else Decimal(0)

    def log_fills(self, state) -> None:
        """Journal each fill once (volume is what the prizes rank). After a
        restart recent fills are logged again; readers dedupe on the key."""
        for f in state.fills:
            k = (f.order_id, f.at_ms, str(f.quantity), str(f.price))
            if k in self.seen_fills:
                continue
            self.seen_fills.add(k)
            self.journal.write("fill", order_id=f.order_id, side=f.side, role=f.role,
                               price=f.price, qty=f.quantity, fee=f.fee, at_ms=f.at_ms)
        if len(self.seen_fills) > 5000:                # fills come back in a short window
            self.seen_fills = {(f.order_id, f.at_ms, str(f.quantity), str(f.price))
                               for f in state.fills}

    async def heartbeat(self, now_ms: int) -> None:
        if (not self.live or now_ms - self.last_beat < self.cfg.heartbeat_ms
                or now_ms < self.backoff_until):
            return
        deadline = str(int(time.time() * 1000) + self.cfg.heartbeat_grace_ms)
        res = await self.ex.send({"type": "dead_man_switch", "deadline_ms": deadline})
        self.journal.write("heartbeat", ok=res.get("ok"), code=res.get("code"))
        if res.get("ok"):
            self.last_beat = now_ms
        elif res.get("code") == "rate_limited":
            self.backoff_until = now_ms + 10_000

    async def step(self) -> list:
        """One read-decide-act cycle. Returns the actions chosen."""
        recovered = await self.ex.recover()
        if recovered == "unresolved":
            self.journal.write("recovery", status=recovered)
            return []
        state, mark_ms = await self.ex.read()
        state.momentum_bps = self.momentum(state.now_ms, state.mark)
        self.guard.update(state)
        self.equity.append((state.now_ms, state.equity))
        self.journal.write("state", mark=state.mark, pos=state.position, equity=state.equity,
                           wallet=state.wallet, day_pnl=self.guard.day_pnl(state),
                           open=len(state.open_orders), mom=round(float(state.momentum_bps), 2),
                           best_bid=state.bids[0].price if state.bids else None,
                           best_ask=state.asks[0].price if state.asks else None)
        self.log_fills(state)
        await self.heartbeat(state.now_ms)
        eod = end_of_day(state, self.cfg)
        if self.stopping or self.guard.halted:
            actions = flatten(state)
        elif eod is not None:
            actions = eod
        elif state.now_ms < self.backoff_until:
            actions = []
        else:
            why = blockers(state, self.cfg, mark_ms)
            if why:
                self.journal.write("blocked", why=why)
                actions = [Cancel(o.order_id, "blocked") for o in state.open_orders
                           if o.side is not None and not o.reduce_only]
            else:
                actions = fee_switch(state, self.cfg) or decide(state, self.cfg)
                if not actions:
                    actions = self.churn.plan(state, self.guard.day_pnl(state),
                                              self.guard.peak_pnl)
                actions = filter_actions(actions, state, self.cfg)
        for a in actions:
            if not self.live:
                self.journal.write("dry_run", **describe(a))
                continue
            res = await self.ex.send(a.to_action())
            self.journal.write("sent", **describe(a), **res)
            code = res.get("code")
            if code == "rate_limited":
                self.backoff_until = state.now_ms + 10_000
                break
            if code == "outcome_unknown":
                break
        return actions

    def report(self, day_start_ms: int, fills: list[dict]) -> dict:
        return day_report(self.equity, day_start_ms, fills)

    async def run(self) -> None:
        while True:
            t0 = time.time()
            acts = None
            try:
                acts = await self.step()
            except Exception as e:  # keep the loop alive; the journal shows why
                self.journal.write("error", error=type(e).__name__, code=getattr(e, "code", None))
                await asyncio.sleep(5)
            if self.stopping and (not self.live or acts == []):
                self.journal.write("stopped")
                return                                # flat, nothing resting
            if self.stopping and self.stop_since is None:
                self.stop_since = time.time()         # SIGTERM or key change
            if self.stopping and time.time() - self.stop_since > self.cfg.stop_timeout_s:
                # e.g. the old key is dead, so no step can succeed and we can
                # never confirm flat; exit anyway so systemd restarts us
                self.journal.write("stopped", timeout=True)
                return
            if not self.stopping and self.key_changed and self.key_changed():
                self.journal.write("key_changed")     # systemd restarts us on the new key
                self.stopping = True
            await asyncio.sleep(max(0.0, self.cfg.loop_ms / 1000 - (time.time() - t0)))


def _mtime(path: str) -> int | None:
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def custody_for(custody: str, key_path: str, init: bool) -> tuple[str, bool]:
    """Resolve the continuity DB. Given a directory, use one DB per bot key
    (named by its public agent key) and initialize it only when it is new;
    an existing DB is never re-initialized."""
    if not os.path.isdir(custody):
        return custody, init
    with open(key_path, encoding="utf-8") as f:
        pub = json.load(f)["delegation"]["material"]["agent_public_key"]
    path = os.path.join(custody, f"agent-{pub[2:18]}.sqlite")
    return path, not os.path.exists(path)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--key", required=True)
    p.add_argument("--installation", required=True)
    p.add_argument("--custody", required=True,
                   help="continuity .sqlite file, or a directory holding one per bot key")
    p.add_argument("--init", action="store_true", help="first run only: create continuity")
    p.add_argument("--live", action="store_true", help="send orders (default: dry run)")
    p.add_argument("--config")
    p.add_argument("--journal", default="data/journal.jsonl")
    p.add_argument("--once", action="store_true", help="one cycle then exit")
    args = p.parse_args(argv)

    from .exchange import LiveExchange
    cfg = Config.load(args.config)
    custody, init = custody_for(args.custody, args.key, args.init)
    ex = LiveExchange.open(args.key, args.installation, custody, init, cfg.order_lifetime_ms)
    day_path = os.path.join(os.path.dirname(os.path.abspath(args.journal)), "day-state.json")
    bot = Bot(ex, cfg, Journal(args.journal), live=args.live,
              day_path=day_path if args.live else None)
    bot.journal.write("start", custody=os.path.basename(custody), init=init, live=args.live)
    stamp = os.stat(args.key).st_mtime_ns
    bot.key_changed = lambda: _mtime(args.key) != stamp

    async def go():
        if args.once:
            acts = await bot.step()
            print(f"one cycle done, {len(acts)} action(s), live={args.live}")
            return
        loop = asyncio.get_running_loop()
        try:
            loop.add_signal_handler(signal.SIGTERM, lambda: setattr(bot, "stopping", True))
        except NotImplementedError:
            pass
        await bot.run()

    try:
        asyncio.run(go())
    finally:
        ex.close()


if __name__ == "__main__":
    main()


__all__ = ["Bot", "Journal", "main", "DAY_MS"]
