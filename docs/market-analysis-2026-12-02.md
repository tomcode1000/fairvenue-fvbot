# TS2 testnet market, 30-minute recording (2026-12-02, ~08:20–08:50 UTC)

Source: public `POST /api/v1/info {"type":"native_market"}` every 2 s, 877 samples, 0 errors.
Raw data: [runs/2026-12-02-public-market-30min.jsonl](runs/2026-12-02-public-market-30min.jsonl).
Reproduce: `python tools/analyze_market.py docs/runs/2026-12-02-public-market-30min.jsonl`.

| Measure | Value |
|---|---|
| Trades by anyone during the window | **0** |
| House LP spread | 6.65 bps median (max 7.48) |
| LP ladder changes | 66, a median of **30 s** apart |
| Mark changes | 178 (range 59,796.5 to 60,152.0, a 0.6% move) |
| Book mid minus mark | median 0.00 bps, min −6.32, **max +23.32** |
| Samples with an LP level ≥ 2 bps through the mark | **71 of 877 (8%)** |

## What it means

1. **There are no maker fills before Dec 10.** Nobody else is trading, so quoting inside the LP
   earns nothing yet. Maker volume depends on other entrants' takers during the scoring days.
2. **The LP goes stale.** The mark moves continuously, while the LP re-quotes about every 30 s
   and does not refill taken levels. During a move, its levels sit through the mark. Equity is
   marked to the oracle, so taking those levels is a gain at once.
3. **A take alone is a directional bet.** With `take_edge_bps=2` and no unwind, the bot ended
   0.008 BTC short during a falling market and showed +$1.35. With a smaller cap the same rule
   lost money. The fix is a reduce-only unwind that fires only when the LP is back within 1 bp of
   the mark. The bot then ends flat, and the profit comes from round trips.

## Backtest (replay of the same 30 minutes, `config.json`)

[runs/2026-12-02-backtest.json](runs/2026-12-02-backtest.json): 48 fills, $2,878 taker volume,
**+$1.03, ending flat**. Sweep over `max_position` with `take_edge_bps=3`:

| cap (BTC) | fills | taker $ | PnL $ | end position |
|---|---|---|---|---|
| 0.004 | 12 | 719 | +0.27 | 0 |
| 0.006 | 24 | 1,439 | +0.52 | 0 |
| 0.010 | 48 | 2,878 | +1.03 | 0 |

Caveats: this is a single 30-minute window. The simulator assumes we win every stale level,
which rivals will contest on Dec 10. Fees are FIXED mode (maker 0.3 bp, taker 1.2 bp).
