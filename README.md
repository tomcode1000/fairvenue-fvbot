# fvbot: a mark-anchored market maker for FairVenue TS2 testnet

![CI](../../actions/workflows/ci.yml/badge.svg) ![CodeQL](../../actions/workflows/codeql.yml/badge.svg)
![tests](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/tomcode1000/fairvenue-fvbot/main/docs/assets/test-summary.json)
![FairVenue](https://img.shields.io/badge/FairVenue-TS2%20testnet-3D36C9) ![Arbitrum Sepolia](https://img.shields.io/badge/chain-Arbitrum%20Sepolia-28A0F0)

A standalone bot for the FairVenue **Bot Building Hackathon** (Dec 10–12, 2026 UTC). It competes
for **top maker volume** and **top taker volume** (an account can win only one). Both need PnL > 0
and an hourly Sharpe > 1 on the day. Market evidence:
[docs/market-analysis-2026-12-02.md](docs/market-analysis-2026-12-02.md). Backtest over 30 real
minutes: +$1.03, ending flat ([docs/runs/2026-12-02-backtest.json](docs/runs/2026-12-02-backtest.json)).

**What's live and what's simulated.** The bot trades on the real FairVenue TS2 testnet through
the official `fairvenue_schema6` SDK, with mock USDC. The backtest and the 80+ unit tests use an
in-memory simulator (`fvbot/exchange.py: SimExchange`).

## Strategy in one paragraph

The house LP rests a 5-level ladder (0.001 BTC per level) about 6.6 bps wide around the oracle
mark. fvbot rests one post-only quote per side **one tick inside the LP**, but never closer than
`edge_bps` to fair value. Any taker hits us before the LP does, so every fill counts as maker
volume and earns edge against the mark, the price equity is marked at. Inventory moves fair value
(`skew_bps`) so the book pulls the position back toward flat. A hard cap (`max_position`) stops
the side that would grow it. When the LP ladder goes stale against a moving mark (a level
`take_edge_bps` through it), the bot takes that level, which shows up as an immediate equity gain.

## Safety rails

| Rail | Where |
|---|---|
| Dry run by default; orders need `--live` | `fvbot/runner.py` |
| Position cap, counting every resting order on that side | `risk.filter_actions` |
| Daily loss limit: flatten and stop until the next UTC day | `risk.DayGuard` |
| Flat by 00:00 UTC: last 10 min no new risk, close near the mark, force-close in the last 3 min | `risk.end_of_day` |
| Pull the quote the mark is running toward (>2 bp in 15 s) so faster takers cannot pick it off; quotes at least 3 bp from the mark | `strategy.target_quotes` |
| Stop on a stale oracle or closed admission, and cancel quotes | `risk.blockers` |
| Dead man's switch heartbeat, so quotes die if the bot dies | `Bot.heartbeat` |
| Unknown outcomes resolved only by `recover_original()`, never resent | `LiveExchange.recover` |
| GTC lifetime of 120 s, so stale quotes expire on their own | `Config.order_lifetime_ms` |
| SIGTERM: kill all, go flat with reduce-only orders, then exit | `Bot.run` |

## Run it

```sh
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q

# keys live OUTSIDE the repo, owner-only
python -m fvbot.runner --key ~/.fairvenue/bot-key.json \
  --installation ~/.fairvenue/installation.json \
  --custody ~/.fairvenue/continuity/original.sqlite --init --once      # first dry run
python -m fvbot.runner ... --config config.json --live                 # trade
```

Replay a recorded market: `python tools/sample_market.py data/m.jsonl 1800 2`, then
`python tools/backtest.py data/m.jsonl config.json`.

24/7 hosting: `deploy/install-lightsail.sh` installs a hardened systemd service.

Alerts: `deploy/push-telegram.sh token.txt` runs `fvbot.notify` as a second, read-only service. It sends hourly PnL/volume/Sharpe reports, the end-of-day verdict (qualifies or not), and alerts for a stalled bot, error bursts, negative day PnL, restarts and key expiry. Send `/status` to the Telegram bot at any time.

## Notes

- On some Windows machines Python fails TLS to `app.fairvenue.xyz` with "certificate has
  expired", because the OS store holds an expired ISRG cross-sign. The server chain is valid.
  The bot verifies against certifi instead (`exchange.use_certifi_tls`), and verification
  stays on.
