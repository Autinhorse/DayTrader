"""VIX 高位买基金的日线规则回测（决策 0021）：用能手算的小例子核对成交和记账。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from trader.analytics.vix_rules import RuleParams, grid, hold_summary, max_drawdown, run, summary


def _data(vix, open_, close=None, low=None, high=None):
    idx = pd.bdate_range("2024-01-02", periods=len(vix), name="date")
    o = pd.Series(open_, index=idx, dtype=float)
    c = o if close is None else pd.Series(close, index=idx, dtype=float)
    lo = pd.concat([o, c], axis=1).min(axis=1) if low is None else pd.Series(low, index=idx)
    hi = pd.concat([o, c], axis=1).max(axis=1) if high is None else pd.Series(high, index=idx)
    fund = pd.DataFrame({"open": o, "high": hi, "low": lo.astype(float), "close": c})
    return fund, pd.Series(vix, index=idx, dtype=float)


P0 = RuleParams(entry_level=25, exit_level=18, stop=None, cost=0.0)


def test_params_are_validated():
    with pytest.raises(ValueError):
        RuleParams(entry_level=18, exit_level=18)
    with pytest.raises(ValueError):
        RuleParams(stop=1.5)
    with pytest.raises(ValueError):
        RuleParams(size=0)


def test_signal_at_close_fills_at_next_open():
    """第 1 天 VIX 收盘 30 发信号，第 2 天开盘买；第 3 天 VIX 收盘 17 发信号，第 4 天开盘卖。"""
    fund, vix = _data(
        vix=[20, 30, 26, 17, 16, 16],
        open_=[100, 90, 80, 95, 110, 111],
        close=[100, 85, 90, 105, 112, 111],
    )
    r = run(fund, vix, P0)
    assert len(r.trades) == 1
    t = r.trades.iloc[0]
    assert t["entry_date"] == fund.index[2] and t["entry_price"] == 80  # 不是信号当天的 85
    assert t["exit_date"] == fund.index[4] and t["exit_price"] == 110
    assert t["ret"] == pytest.approx(110 / 80 - 1)
    assert t["reason"] == "vix" and t["days"] == 2
    assert t["vix_entry"] == 30 and t["vix_exit"] == 17
    assert r.in_position.to_list() == [False, False, True, True, False, False]
    assert r.equity.iloc[-1] == pytest.approx(110 / 80)
    assert r.equity.iloc[2] == pytest.approx(90 / 80)  # 进场当天按收盘价记


def test_no_trade_below_entry_level():
    fund, vix = _data(vix=[20, 24.9, 22, 17], open_=[100, 90, 80, 95])
    r = run(fund, vix, P0)
    assert r.trades.empty
    assert r.equity.to_list() == [1.0, 1.0, 1.0, 1.0]
    assert np.isnan(summary(r)["win_rate"]) and summary(r)["trades"] == 0


def test_confirm_waits_for_vix_to_fall():
    fund, vix = _data(vix=[20, 30, 35, 33, 17, 16], open_=[100, 90, 80, 70, 75, 85])
    plain = run(fund, vix, P0).trades.iloc[0]
    waited = run(fund, vix, RuleParams(25, 18, confirm=True, stop=None, cost=0.0)).trades.iloc[0]
    assert plain["entry_price"] == 80  # 第 1 天信号
    assert waited["entry_price"] == 75  # 第 3 天 VIX 才低于前一天，第 4 天开盘买


def test_stop_fills_at_stop_price_inside_the_day():
    fund, vix = _data(
        vix=[30, 30, 30, 30],
        open_=[100, 100, 98, 97],
        close=[100, 99, 97, 97],
        low=[100, 99, 80, 97],
    )
    r = run(fund, vix, RuleParams(25, 18, stop=0.10, cost=0.0, cooldown=5))
    t = r.trades.iloc[0]
    assert t["reason"] == "stop" and t["exit_date"] == fund.index[2]
    assert t["exit_price"] == pytest.approx(90) and t["ret"] == pytest.approx(-0.10)
    assert t["worst"] == pytest.approx(-0.20)  # 途中最低到过 80
    assert len(r.trades) == 1  # 止损后的冷却期内不再进场


def test_gap_through_stop_fills_at_open_and_loses_more():
    fund, vix = _data(vix=[30, 30, 30, 30], open_=[100, 100, 60, 60], close=[100, 100, 60, 60])
    t = run(fund, vix, RuleParams(25, 18, stop=0.10, cost=0.0)).trades.iloc[0]
    assert t["reason"] == "stop" and t["exit_price"] == 60
    assert t["ret"] == pytest.approx(-0.40)  # 设的是 10%，跳空后实际亏 40%


def test_reentry_after_cooldown():
    fund, vix = _data(
        vix=[30] * 8,
        open_=[100, 100, 100, 100, 100, 100, 100, 100],
        low=[100, 100, 85, 100, 100, 100, 100, 100],
    )
    r = run(fund, vix, RuleParams(25, 18, stop=0.10, cost=0.0, cooldown=2))
    assert r.trades["reason"].to_list() == ["stop", "end"]
    assert r.trades.iloc[1]["entry_date"] == fund.index[5]  # 第 2 天止损，第 4 天才能发信号


def test_time_exit_and_costs():
    fund, vix = _data(vix=[30] * 6, open_=[100, 100, 101, 102, 103, 104])
    r = run(fund, vix, RuleParams(25, 18, stop=None, max_hold=2, cost=0.01, cooldown=0))
    t = r.trades.iloc[0]
    assert t["reason"] == "time" and t["days"] == 2  # 第 1、2 天持有，第 3 天开盘卖
    assert t["ret"] == pytest.approx(102 * 0.99 / (100 * 1.01) - 1)


def test_open_trade_is_closed_at_last_close():
    fund, vix = _data(vix=[30, 30, 30], open_=[100, 100, 100], close=[100, 105, 110])
    r = run(fund, vix, P0)
    t = r.trades.iloc[0]
    assert t["reason"] == "end" and t["exit_price"] == 110
    assert r.equity.iloc[-1] == pytest.approx(1.10)


def test_size_scales_equity_but_not_trade_returns():
    fund, vix = _data(vix=[30, 30, 17, 16], open_=[100, 100, 100, 80], close=[100, 100, 90, 80])
    full = run(fund, vix, P0)
    half = run(fund, vix, RuleParams(25, 18, stop=None, cost=0.0, size=0.5))
    assert full.trades.iloc[0]["ret"] == pytest.approx(-0.2)
    assert half.trades.iloc[0]["ret"] == pytest.approx(-0.2)
    assert full.equity.iloc[-1] == pytest.approx(0.8)
    assert half.equity.iloc[-1] == pytest.approx(0.95 * (1 - 0.5 * (1 - 80 / 90)))


def test_summary_grid_and_hold():
    fund, vix = _data(
        vix=[20, 30, 26, 17, 16, 30, 30, 17, 16],
        open_=[100, 90, 80, 95, 110, 100, 100, 90, 80],
    )
    r = run(fund, vix, P0)
    s = summary(r)
    assert s["trades"] == 2 and s["win_rate"] == 0.5
    assert s["best"] == pytest.approx(110 / 80 - 1) and s["worst"] == pytest.approx(-0.2)
    assert s["total"] == pytest.approx(110 / 80 * 0.8 - 1)
    assert s["max_drawdown"] == pytest.approx(max_drawdown(r.equity))
    g = grid(fund, vix, [25, 28], [18, 26], [None, 0.1], base=P0)
    assert len(g) == 6  # 25/26 的组合（出场高于进场）被跳过
    assert set(g.columns) >= {"entry", "exit", "stop", "confirm", "trades", "annual"}
    h = hold_summary(fund)
    assert h["total"] == pytest.approx(-0.2) and h["max_drawdown"] == pytest.approx(80 / 110 - 1)
