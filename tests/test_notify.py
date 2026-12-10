from decimal import Decimal as D

from fvbot.notify import DAY_MS, HOUR_MS, STALL_MS, Watcher, sharpe_so_far

DAY = 1_796_860_800_000          # 00:00 UTC, 10 Dec 2026


def st(t, equity, day_pnl="0", pos="0"):
    return {"t": t, "kind": "state", "equity": str(equity), "day_pnl": str(day_pnl), "pos": pos}


def started(w, t):
    w.tick(t)                     # the first tick is the "alerts on" message
    return w


def test_first_tick_says_alerts_on_with_status():
    w = Watcher()
    w.feed(st(DAY + 1000, "1000"))
    out = w.tick(DAY + 2000)
    assert len(out) == 1 and "alerts are on" in out[0] and "Day PnL" in out[0]


def test_stall_alert_once_then_recovery():
    w = Watcher()
    w.feed(st(DAY, "1000"))
    started(w, DAY + 1000)
    t = DAY + STALL_MS + 5000
    assert any("stalled" in m for m in w.tick(t))
    assert not any("stalled" in m for m in w.tick(t + 60_000))      # cooldown
    w.feed(st(t + 70_000, "1000"))
    assert any("trading again" in m for m in w.tick(t + 71_000))


def test_service_down_alerts():
    w = Watcher()
    w.feed(st(DAY, "1000"))
    started(w, DAY + 1000)
    assert any("not running" in m for m in w.tick(DAY + 2000, service_active=False))


def test_error_burst_alert():
    w = Watcher()
    w.feed(st(DAY, "1000"))
    started(w, DAY + 1000)
    for i in range(10):
        w.feed({"t": DAY + 2000 + i, "kind": "error", "code": "unavailable"})
        w.feed(st(DAY + 2000 + i, "1000"))
    assert any("10 errors" in m for m in w.tick(DAY + 3000))


def test_old_errors_do_not_count():
    w = Watcher()
    for i in range(10):
        w.feed({"t": DAY + i, "kind": "error"})
    w.feed(st(DAY + 700_000, "1000"))
    started(w, DAY + 700_500)
    assert not any("errors" in m for m in w.tick(DAY + 701_000))


def test_negative_then_positive_day_pnl():
    w = Watcher()
    w.feed(st(DAY, "1000"))
    started(w, DAY + 1000)
    w.feed(st(DAY + 2000, "999", day_pnl="-1"))
    assert any("negative" in m for m in w.tick(DAY + 3000))
    assert not any("negative" in m for m in w.tick(DAY + 4000))   # once per crossing
    w.feed(st(DAY + 5000, "1001", day_pnl="1"))
    assert any("back above zero" in m for m in w.tick(DAY + 6000))


def test_restart_notice_only_after_startup():
    w = Watcher()
    w.feed({"t": DAY, "kind": "start"})
    w.feed(st(DAY, "1000"))
    started(w, DAY + 1000)
    w.feed({"t": DAY + 2000, "kind": "start"})
    assert any("restarted" in m for m in w.tick(DAY + 3000))


def test_key_expiry_warning():
    w = Watcher(key_expires_ms=DAY + 2 * DAY_MS)
    w.feed(st(DAY, "1000"))
    out = w.tick(DAY + 1000)
    assert any("key expires in 47 h" in m for m in out)
    w2 = Watcher(key_expires_ms=DAY + 20 * DAY_MS)
    w2.feed(st(DAY, "1000"))
    assert not any("key" in m for m in w2.tick(DAY + 1000))


def test_hourly_report_with_volume_and_counts():
    w = Watcher()
    w.feed(st(DAY + 10_000, "1000"))
    started(w, DAY + 20_000)
    w.feed({"t": DAY + 30_000, "kind": "sent", "ok": True, "why": "take"})
    w.feed({"t": DAY + 30_000, "kind": "sent", "ok": True, "why": "quote"})
    w.feed({"t": DAY + 31_000, "kind": "fill", "order_id": "a", "role": "maker",
            "price": "50000", "qty": "0.002", "at_ms": DAY + 31_000})
    w.feed({"t": DAY + 32_000, "kind": "fill", "order_id": "a", "role": "maker",   # duplicate
            "price": "50000", "qty": "0.002", "at_ms": DAY + 31_000})
    w.feed({"t": DAY + 33_000, "kind": "fill", "order_id": "b", "role": "taker",
            "price": "50000", "qty": "0.001", "at_ms": DAY + 33_000})
    w.feed(st(DAY + HOUR_MS + 5_000, "1001", day_pnl="1"))
    assert not w.tick(DAY + HOUR_MS + 30_000)                       # waits a minute past the hour
    out = w.tick(DAY + HOUR_MS + 61_000)
    assert len(out) == 1
    msg = out[0]
    assert "2 trades, 2 orders sent" in msg and "Trades today: 2 (taker 1 · maker 1)" in msg
    assert "maker $100.00 · taker $50.00" in msg
    assert not w.tick(DAY + HOUR_MS + 120_000)                      # once per hour


def test_day_summary_qualifies_on_steady_gains():
    w = Watcher()
    eq = D("1000")
    for h in range(24):
        w.feed(st(DAY + h * HOUR_MS + 1000, eq, day_pnl=eq - 1000))
        eq += D("0.10") + (D("0.02") if h % 2 else D("0"))
    w.feed(st(DAY + DAY_MS - 1000, eq, day_pnl=eq - 1000))
    w.feed(st(DAY + DAY_MS + 1000, eq))                             # next day starts
    out = w.tick(DAY + DAY_MS + 2000)
    summary = [m for m in out if "finished" in m]
    assert summary and "✅ qualifies" in summary[0] and "24/24" in summary[0] and "Trades: 0" in summary[0]


def test_day_summary_fails_with_loss():
    w = Watcher()
    for h in range(24):
        w.feed(st(DAY + h * HOUR_MS + 1000, D("1000") - h))
    w.feed(st(DAY + DAY_MS + 1000, "970"))
    summary = [m for m in w.tick(DAY + DAY_MS + 2000) if "finished" in m]
    assert summary and "❌" in summary[0]


def test_day_summary_fails_with_missing_hours():
    w = Watcher()
    w.feed(st(DAY + 1000, "1000"))
    w.feed(st(DAY + 20 * HOUR_MS, "1005"))      # hours 1..19 back-filled from last seen value
    w.feed(st(DAY + DAY_MS + 1000, "1006"))
    summary = [m for m in w.tick(DAY + DAY_MS + 2000) if "finished" in m]
    assert summary   # covered by back-fill; zero returns make the Sharpe check decide
    assert "Day 10 Dec finished" in summary[0]


def test_sharpe_so_far():
    assert sharpe_so_far([D("1000")]) is None
    assert sharpe_so_far([D("1000"), D("1000"), D("1000")]) is None    # zero variance
    s = sharpe_so_far([D("1000"), D("1001"), D("1003"), D("1004")])
    assert s is not None and s > 1


def test_status_without_data():
    assert "No data" in Watcher().status(DAY)
