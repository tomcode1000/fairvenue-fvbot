"""The hackathon's scoring math, so the bot can watch its own standing.

Rules (fairvenue.xyz/hackathon/rules): PnL is the change in equity over one
UTC day; Sharpe is mean/std of the 24 hourly returns times sqrt(8760), no
risk-free rate; all 24 returns must exist with non-zero variance.
"""
from __future__ import annotations

import math
from decimal import Decimal

HOUR_MS = 3_600_000
DAY_MS = 86_400_000


def hourly_equity(samples: list[tuple[int, Decimal]], day_start_ms: int) -> list[Decimal | None]:
    """Equity at each of the 25 hour marks of a day (last sample at or before)."""
    marks: list[Decimal | None] = []
    samples = sorted(samples)
    i, last = 0, None
    for h in range(25):
        edge = day_start_ms + h * HOUR_MS
        while i < len(samples) and samples[i][0] <= edge:
            last = samples[i][1]
            i += 1
        marks.append(last)
    return marks


def hourly_returns(marks: list[Decimal | None]) -> list[float] | None:
    """Simple returns between hour marks; None if any hour is missing."""
    if any(m is None or m == 0 for m in marks):
        return None
    return [float((b - a) / a) for a, b in zip(marks, marks[1:])]  # type: ignore[operator]


def sharpe(returns: list[float] | None) -> float | None:
    """Annualized Sharpe as the rules define it; None if not qualifying."""
    if not returns or len(returns) != 24:
        return None
    mean = sum(returns) / len(returns)
    var = sum((r - mean) ** 2 for r in returns) / len(returns)
    if var == 0:
        return None
    return mean / math.sqrt(var) * math.sqrt(8760)


def day_report(samples: list[tuple[int, Decimal]], day_start_ms: int,
               fills: list[dict] | None = None) -> dict:
    marks = hourly_equity(samples, day_start_ms)
    rets = hourly_returns(marks)
    s = sharpe(rets)
    pnl = None if marks[0] is None or marks[-1] is None else marks[-1] - marks[0]
    maker = taker = Decimal(0)
    for f in fills or []:
        if day_start_ms <= int(f["at_ms"]) < day_start_ms + DAY_MS:
            notional = Decimal(f["price"]) * Decimal(f["quantity"])
            if f["role"] == "maker":
                maker += notional
            else:
                taker += notional
    return {"pnl": None if pnl is None else str(pnl), "sharpe": s,
            "qualifies": bool(pnl is not None and pnl > 0 and s is not None and s > 1),
            "maker_volume": str(maker), "taker_volume": str(taker),
            "hours_covered": sum(m is not None for m in marks)}
