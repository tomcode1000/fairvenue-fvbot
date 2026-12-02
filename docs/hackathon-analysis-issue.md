# [Hackathon analysis] Reference LP lags the mark by up to 20 bps; Windows SDK and clock pitfalls

**Draft. Not posted yet.** Target: a GitHub issue in `FairVenue/fairvenue-agent-kit`.

## Summary

1. **The reference LP ladder goes stale against the mark.** Its levels sit up to 20 bps on the
   wrong side of the oracle mark for about 14 s at a time. Any bot can take them for an
   immediate gain in mark-to-market equity, which drains the LP. This likely shapes who wins the
   taker prize.
2. **The native SDK does not import on Windows.** It fails with a generic `invalid_input`.
3. **A fast local clock silently breaks one-shot orders.** WSL2 can make this happen even on a
   machine whose own clock looks fine.
4. **Python TLS fails on some Windows machines.** The error is "certificate has expired", while
   the server's chain is valid.

All data comes from public endpoints and from my own bot's journal. There is no key material in
any linked file. Raw data and scripts: https://github.com/tomcode1000/fairvenue-fvbot

## 1. LP staleness (public `native_market`, 877 samples over 30 min, 2026-12-02 ~08:20 UTC)

| Measure | Value |
|---|---|
| LP ladder changes | 66, a median of **30 s** apart |
| Mark changes | 178 (continuous) |
| Samples with an LP level ≥ 2 bps through the mark | 71 / 877 (**8%**) |
| Episodes ≥ 3 bps through the mark | 4, median **14 s** long, worst **20 bps** |
| Book mid minus mark | median 0.00 bps, max **+23.3 bps** |

Equity is marked to the oracle, and the LP doesn't refill taken levels between refreshes. So
whoever has the lowest latency to `app.fairvenue.xyz` takes these levels during a fast move, at
the LP's expense. My bot did this live from AWS ap-northeast-1 (~37 ms per request; the API
resolves to 18.181.13.110 in Tokyo). From West Africa, the same signed action took 6–7 s, which
is far too slow to compete.

**Suggestions:**
- Re-quote the LP when the mark moves more than the half-spread, not only on a timer.
- Or cap how far LP levels may sit through the mark.
- At minimum, document the refresh interval so entrants compete on strategy, not geography.

## 2. SDK fails on Windows with an opaque error

`load_native_testnet_installation` calls `os.open(..., os.O_NOFOLLOW | ...)`.
`os.O_NOFOLLOW` doesn't exist on Windows, so it raises `AttributeError`, which the loader turns
into `AgentError("invalid_input")`. The README says the MCP server needs WSL on Windows, but the
SDK's own README doesn't. Users see "Agent request refused. Keep any pending signed request
before retrying." with no hint about the platform.

**Suggestion:** check `os.name == "nt"` up front and raise a clear "use WSL / Linux / macOS"
error.

## 3. Clock skew breaks one-shot orders

`submit()` sets the expiry from `max(local_now, protocol_time) + lifetime`. If the local clock
runs fast, a 30 s IOC carries an expiry more than 60 s ahead of the server, and the server
refuses it. On my machine, Windows ran **85 s fast** with the Windows Time service stopped.
WSL2 periodically copies the host clock, so the WSL clock **jumped ~80 s** mid-run, even though
it had been correct at start.

**Suggestions:**
- Have `submit()` warn or refuse when local time is more than ~15 s off `protocol_time_ms`.
- Mention NTP in the setup docs.

## 4. "certificate has expired" on some Windows Python installs

`ssl.create_default_context()` on Windows loads the OS root store. One machine had an expired
ISRG cross-sign that OpenSSL chose first, so every request failed. The server chain is valid
(Let's Encrypt YE1 → Root YE). Verifying against `certifi` works. A short FAQ entry would save
Windows users time.
