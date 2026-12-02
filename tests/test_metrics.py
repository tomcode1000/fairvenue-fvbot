import math
from decimal import Decimal as D

from fvbot.metrics import HOUR_MS, day_report, hourly_equity, hourly_returns, sharpe

DAY0 = 1_796_169_600_000  # 2026-12-02 00:00 UTC


def series(values):
    return [(DAY0 + h * HOUR_MS, D(v)) for h, v in enumerate(values)]


def test_hourly_equity_uses_last_sample_at_or_before_mark():
    s = [(DAY0 - 10, D("100")), (DAY0 + 5, D("101")), (DAY0 + HOUR_MS, D("102"))]
    marks = hourly_equity(s, DAY0)
    assert marks[0] == D("100") and marks[1] == D("102") and marks[24] == D("102")


def test_missing_start_disqualifies():
    marks = hourly_equity([(DAY0 + 1, D("100"))], DAY0)
    assert marks[0] is None and hourly_returns(marks) is None


def test_sharpe_matches_rule_formula():
    vals = [100 + i * 0.1 + (0.05 if i % 2 else 0) for i in range(25)]
    rets = hourly_returns(hourly_equity(series([str(v) for v in vals]), DAY0))
    mean = sum(rets) / 24
    std = math.sqrt(sum((r - mean) ** 2 for r in rets) / 24)
    assert math.isclose(sharpe(rets), mean / std * math.sqrt(8760))


def test_zero_variance_does_not_qualify():
    assert sharpe([0.0] * 24) is None
    assert sharpe([0.001] * 24) is None


def test_needs_exactly_24_returns():
    assert sharpe([0.1, 0.2]) is None
    assert sharpe(None) is None


def test_day_report_qualifies_on_steady_gains():
    vals = [str(10000 + i * 2 + (1 if i % 3 == 0 else 0)) for i in range(25)]
    r = day_report(series(vals), DAY0)
    assert r["qualifies"] and D(r["pnl"]) > 0 and r["sharpe"] > 1 and r["hours_covered"] == 25


def test_day_report_losing_day_does_not_qualify():
    vals = [str(10000 - i) for i in range(24)] + ["9970"]
    assert not day_report(series(vals), DAY0)["qualifies"]


def test_day_report_splits_volume_by_role_and_day():
    fills = [{"at_ms": DAY0 + 10, "price": "60000", "quantity": "0.002", "role": "maker"},
             {"at_ms": DAY0 + 20, "price": "60000", "quantity": "0.001", "role": "taker"},
             {"at_ms": DAY0 - 1, "price": "60000", "quantity": "1", "role": "maker"}]
    r = day_report(series(["1"] * 25), DAY0, fills)
    assert D(r["maker_volume"]) == D("120") and D(r["taker_volume"]) == D("60")
