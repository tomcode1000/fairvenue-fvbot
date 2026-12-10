"""Telegram alerts for the live bot. Runs as its own service and only READS
the bot's journal, so a notifier bug can never touch trading.

    python -m fvbot.notify --journal /var/lib/fvbot/journal.jsonl \
        --telegram /etc/fvbot/telegram.json --key /etc/fvbot/bot-key.json

telegram.json holds {"token": "..."}; the chat is the first one that sends
the bot a message, saved to --chat-file. Messages:
  hourly report, end-of-day result (does the day qualify?), and alerts:
  stalled / service down, error bursts, day PnL below zero, restarts,
  bot key close to expiry. Send /status for a report at any time.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal

HOUR_MS = 3_600_000
DAY_MS = 86_400_000
STALL_MS = 180_000
ERROR_BURST = 10            # errors within ERROR_WINDOW_MS
ERROR_WINDOW_MS = 600_000
COOLDOWN_MS = 1_800_000     # per alert kind
KEY_WARN_MS = 3 * DAY_MS


def fmt(x: Decimal | float | None, sign: bool = True) -> str:
    if x is None:
        return "n/a"
    return f"{float(x):+.2f}" if sign else f"{float(x):.2f}"


def hhmm(ms: int) -> str:
    return time.strftime("%H:%M", time.gmtime(ms / 1000))


def day_name(day_start_ms: int) -> str:
    return time.strftime("%d %b", time.gmtime(day_start_ms / 1000))


def sharpe_so_far(marks: list[Decimal]) -> float | None:
    """The rules' Sharpe (mean/std of hourly returns x sqrt(8760)) over the
    hours completed so far; None with fewer than 2 returns or zero variance."""
    rets = [float((b - a) / a) for a, b in zip(marks, marks[1:]) if a]
    if len(rets) < 2:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return None if var == 0 else mean / math.sqrt(var) * math.sqrt(8760)


@dataclass
class Watcher:
    """Pure state machine: feed journal rows, ask for messages at a time."""
    key_expires_ms: int | None = None
    last_state: dict | None = None
    last_state_ms: int = 0
    # equity at each hour boundary of the current day: hour -> equity
    hour_marks: dict[int, Decimal] = field(default_factory=dict)
    day_start: int | None = None
    prev_equity: Decimal | None = None           # last equity seen (for hour marks)
    fills: dict = field(default_factory=dict)    # dedupe key -> (t, role, notional)
    errors: list[int] = field(default_factory=list)
    actions_hour: int = 0
    takes_hour: int = 0
    last_alert: dict[str, int] = field(default_factory=dict)
    negative: bool = False
    stalled: bool = False
    pending: list[str] = field(default_factory=list)
    reported_hour: int | None = None
    started: bool = False

    # ---- feeding -----------------------------------------------------------
    def feed(self, row: dict) -> None:
        t, kind = int(row.get("t", 0)), row.get("kind")
        if kind == "state":
            self._state(t, row)
        elif kind == "fill":
            k = (row.get("order_id"), row.get("at_ms"), str(row.get("qty")), str(row.get("price")))
            if k not in self.fills:
                at = int(row.get("at_ms") or t)
                self.fills[k] = (at, row.get("role"), Decimal(str(row["price"])) * Decimal(str(row["qty"])))
        elif kind == "error":
            self.errors.append(t)
        elif kind == "sent" and row.get("ok"):
            self.actions_hour += 1
            if row.get("why") in ("take", "churn"):
                self.takes_hour += 1
        elif kind == "start" and self.started:
            self.pending.append("♻️ Bot restarted and is starting up.")

    def _state(self, t: int, row: dict) -> None:
        eq = Decimal(str(row["equity"]))
        day = t - t % DAY_MS
        if self.day_start is None:
            self.day_start = day
        if day != self.day_start:                         # crossed midnight
            self.hour_marks[24] = self.prev_equity if self.prev_equity is not None else eq
            self.pending.append(self._day_summary())
            self.day_start, self.hour_marks, self.negative = day, {}, False
            cutoff = day - DAY_MS
            self.fills = {k: v for k, v in self.fills.items() if v[0] >= cutoff}
        hour = (t - day) // HOUR_MS
        if hour not in self.hour_marks:                   # first sample of this hour
            for h in range(hour + 1):                     # equity at boundary = last seen before it
                self.hour_marks.setdefault(h, self.prev_equity if self.prev_equity is not None else eq)
        self.prev_equity, self.last_state, self.last_state_ms = eq, row, t

    # ---- numbers -----------------------------------------------------------
    def volume(self, start: int, end: int) -> tuple[Decimal, Decimal]:
        maker = taker = Decimal(0)
        for at, role, notional in self.fills.values():
            if start <= at < end:
                if role == "maker":
                    maker += notional
                else:
                    taker += notional
        return maker, taker

    def trades(self, start: int, end: int) -> tuple[int, int]:
        """(maker, taker) fill counts in [start, end)."""
        maker = taker = 0
        for at, role, _ in self.fills.values():
            if start <= at < end:
                if role == "maker":
                    maker += 1
                else:
                    taker += 1
        return maker, taker

    def marks(self) -> list[Decimal]:
        return [self.hour_marks[h] for h in sorted(self.hour_marks)]

    def day_pnl(self) -> Decimal | None:
        s = self.last_state
        return None if s is None or s.get("day_pnl") is None else Decimal(str(s["day_pnl"]))

    # ---- messages ----------------------------------------------------------
    def status(self, now_ms: int) -> str:
        s = self.last_state
        if s is None:
            return "No data from the bot yet."
        day = self.day_start or now_ms - now_ms % DAY_MS
        maker, taker = self.volume(day, day + DAY_MS)
        n_maker, n_taker = self.trades(day, day + DAY_MS)
        sh = sharpe_so_far(self.marks() + ([self.prev_equity] if self.prev_equity is not None else []))
        age = (now_ms - self.last_state_ms) // 1000
        return (f"📊 fvbot · {hhmm(now_ms)} UTC\n"
                f"Day PnL: {fmt(self.day_pnl())} USDC\n"
                f"Equity: {fmt(Decimal(str(s['equity'])), False)} · position {s.get('pos')} BTC\n"
                f"Trades today: {n_maker + n_taker} (taker {n_taker} · maker {n_maker})\n"
                f"Volume today: maker ${fmt(maker, False)} · taker ${fmt(taker, False)}\n"
                f"Sharpe so far: {fmt(sh, False) if sh is not None else 'n/a'} (needs > 1)\n"
                f"Last update {age}s ago")

    def _day_summary(self) -> str:
        day = self.day_start or 0
        marks = [self.hour_marks.get(h) for h in range(25)]
        have = [m for m in marks if m is not None]
        pnl = (have[-1] - have[0]) if len(have) >= 2 else None
        sh = sharpe_so_far(have) if len(have) == 25 else None
        maker, taker = self.volume(day, day + DAY_MS)
        n_maker, n_taker = self.trades(day, day + DAY_MS)
        ok = pnl is not None and pnl > 0 and sh is not None and sh > 1
        verdict = "✅ qualifies for a volume prize" if ok else "❌ does not qualify (needs PnL > 0 and Sharpe > 1, all 24 hours)"
        return (f"🏁 Day {day_name(day)} finished\n"
                f"PnL: {fmt(pnl)} USDC · Sharpe: {fmt(sh, False) if sh is not None else 'n/a'}\n"
                f"Trades: {n_maker + n_taker} (taker {n_taker} · maker {n_maker})\n"
                f"Volume: maker ${fmt(maker, False)} · taker ${fmt(taker, False)}\n"
                f"Hours covered: {len(have) - 1 if have else 0}/24\n{verdict}")

    def _alert(self, kind: str, text: str, now_ms: int) -> list[str]:
        if now_ms - self.last_alert.get(kind, -COOLDOWN_MS - 1) <= COOLDOWN_MS:
            return []
        self.last_alert[kind] = now_ms
        return [text]

    def tick(self, now_ms: int, service_active: bool = True) -> list[str]:
        out, self.pending = self.pending, []
        if not self.started:
            self.started = True
            out.append("🔔 fvbot alerts are on. Send /status any time.\n\n" + self.status(now_ms))
        # stalled or down
        quiet = self.last_state_ms and now_ms - self.last_state_ms > STALL_MS
        if not service_active or quiet:
            why = "service is not running" if not service_active else \
                f"no update for {(now_ms - self.last_state_ms) // 60000} min"
            out += self._alert("stall", f"🚨 Bot stalled: {why}. Check the server.", now_ms)
            self.stalled = True
        elif self.stalled:
            self.stalled = False
            self.last_alert.pop("stall", None)
            out.append("✅ Bot is trading again.")
        # error burst
        self.errors = [t for t in self.errors if now_ms - t <= ERROR_WINDOW_MS]
        if len(self.errors) >= ERROR_BURST:
            out += self._alert("errors", f"⚠️ {len(self.errors)} errors in the last 10 min "
                               "(exchange refusing requests?).", now_ms)
        # negative day
        pnl = self.day_pnl()
        if pnl is not None and pnl < 0 and not self.negative:
            self.negative = True
            out.append(f"⚠️ Day PnL is negative ({fmt(pnl)} USDC). The day only qualifies if it ends above 0.")
        elif pnl is not None and pnl > 0 and self.negative:
            self.negative = False
            out.append(f"👍 Day PnL back above zero ({fmt(pnl)} USDC).")
        # key expiry
        if self.key_expires_ms and self.key_expires_ms - now_ms < KEY_WARN_MS:
            left = max(0, (self.key_expires_ms - now_ms) // HOUR_MS)
            out += self._alert("key", f"🔑 Bot key expires in {left} h. Create a new one and push it.",
                               now_ms)
        # hourly report, once per hour, a minute after the hour
        hour_id = now_ms // HOUR_MS
        if self.reported_hour is None:
            self.reported_hour = hour_id
        elif hour_id != self.reported_hour and now_ms % HOUR_MS >= 60_000 and self.last_state:
            self.reported_hour = hour_id
            h0 = now_ms - now_ms % HOUR_MS - HOUR_MS
            maker, taker = self.volume(h0, h0 + HOUR_MS)
            n_maker, n_taker = self.trades(h0, h0 + HOUR_MS)
            out.append(self.status(now_ms) +
                       f"\nLast hour: {n_maker + n_taker} trades, {self.actions_hour} orders sent, "
                       f"maker ${fmt(maker, False)} · taker ${fmt(taker, False)}")
            self.actions_hour = self.takes_hour = 0
        return out


# ---- I/O (thin, not unit tested) ----------------------------------------------

class Telegram:
    def __init__(self, token: str, chat_file: str):
        self.base = f"https://api.telegram.org/bot{token}/"
        self.chat_file = chat_file
        self.chat_id = None
        self.offset = 0
        try:
            with open(chat_file, encoding="utf-8") as f:
                self.chat_id = json.load(f)["chat_id"]
        except (OSError, ValueError, KeyError):
            pass

    def _call(self, method: str, **params) -> dict:
        data = urllib.parse.urlencode(params).encode()
        with urllib.request.urlopen(self.base + method, data=data, timeout=20) as r:
            return json.load(r)

    def commands(self) -> list[str]:
        """New messages from the owner chat; the first chat to write becomes owner."""
        res = self._call("getUpdates", offset=self.offset, timeout=0)
        out = []
        for u in res.get("result", []):
            self.offset = u["update_id"] + 1
            msg = u.get("message") or {}
            chat = (msg.get("chat") or {}).get("id")
            if chat is None:
                continue
            if self.chat_id is None:
                self.chat_id = chat
                tmp = self.chat_file + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump({"chat_id": chat}, f)
                os.replace(tmp, self.chat_file)
            if chat == self.chat_id:
                out.append((msg.get("text") or "").strip())
        return out

    def send(self, text: str) -> None:
        if self.chat_id is not None:
            self._call("sendMessage", chat_id=self.chat_id, text=text)


def key_expiry(path: str) -> int | None:
    try:
        with open(path, encoding="utf-8") as f:
            return int(json.load(f)["delegation"]["material"]["expires_at_ms"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def service_active(name: str) -> bool:
    try:
        r = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        return True                                   # cannot tell: rely on the stall check


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--journal", required=True)
    ap.add_argument("--telegram", required=True)
    ap.add_argument("--chat-file", default="/var/lib/fvbot/telegram-chat.json")
    ap.add_argument("--key")
    ap.add_argument("--service", default="fvbot")
    ap.add_argument("--every", type=float, default=10.0)
    args = ap.parse_args()
    with open(args.telegram, encoding="utf-8") as f:
        tg = Telegram(json.load(f)["token"], args.chat_file)

    w = Watcher()
    now = int(time.time() * 1000)
    day = now - now % DAY_MS
    pos = 0
    with open(args.journal, encoding="utf-8") as f:   # replay today so numbers start right
        for line in f:
            pos += len(line.encode("utf-8"))
            if '"t": 17' not in line[:20]:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("t", 0) >= day - 120_000:
                w.feed(row)
    w.pending.clear()
    w.errors.clear()
    w.actions_hour = w.takes_hour = 0
    held: list[str] = []

    while True:
        try:
            w.key_expires_ms = key_expiry(args.key) if args.key else None
            with open(args.journal, "rb") as f:
                if os.fstat(f.fileno()).st_size < pos:
                    pos = 0                               # journal rotated
                f.seek(pos)
                chunk = f.read()
            nl = chunk.rfind(b"\n")
            if nl >= 0:
                pos += nl + 1
                for line in chunk[:nl].decode("utf-8", "replace").splitlines():
                    try:
                        w.feed(json.loads(line))
                    except ValueError:
                        pass
            now = int(time.time() * 1000)
            msgs = w.tick(now, service_active(args.service))
            for text in tg.commands():
                if text.lower().startswith(("/status", "/start", "status")):
                    msgs.append(w.status(now))
            if tg.chat_id is None:
                held = (held + msgs)[-5:]                 # keep a few until the owner writes
            else:
                for m in held + msgs:
                    tg.send(m)
                held = []
        except Exception as e:  # network blips: keep going
            print(f"notify: {type(e).__name__}: {e}", flush=True)
        time.sleep(args.every)


if __name__ == "__main__":
    main()
