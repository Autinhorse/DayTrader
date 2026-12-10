"""VIX 统计（决策 0020）：用手算得出的小例子核对口径。不联网。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from trader.analytics import vix as V


def _daily(close, high=None, low=None):
    idx = pd.bdate_range("2024-01-02", periods=len(close), name="date")
    c = pd.Series(close, index=idx, dtype=float)
    return pd.DataFrame(
        {
            "open": c,
            "high": c if high is None else pd.Series(high, index=idx, dtype=float),
            "low": c if low is None else pd.Series(low, index=idx, dtype=float),
            "close": c,
        }
    )


def test_parse_cboe_csv():
    text = (
        "DATE,OPEN,HIGH,LOW,CLOSE\n01/03/1990,18.19,18.5,18.0,18.2\n"
        "01/02/1990,17.24,17.24,17.24,17.24\n"
    )
    d = V.parse_cboe_csv(text)
    assert list(d.index) == [pd.Timestamp("1990-01-02"), pd.Timestamp("1990-01-03")]
    assert d.loc["1990-01-03", "high"] == 18.5


def test_level_summary_and_bands():
    d = _daily([10, 13, 15, 17, 45])
    s = V.level_summary(d)
    assert s["days"] == 5 and s["p50"] == 15 and s["min"] == 10 and s["max"] == 45
    t = V.time_in_bands(d)
    assert t.loc["< 12", "days"] == 1
    assert t.loc["12–14", "days"] == 1
    assert t.loc[">= 40", "days"] == 1
    assert t["share"].sum() == pytest.approx(1.0)


def test_forward_window_excludes_entry_day_and_needs_full_horizon():
    """进场日当天的最高价不算；后面不够 N 天的日子不进样本。"""
    d = _daily([100, 100, 100, 100], high=[150, 100, 103, 100], low=[100, 100, 100, 90])
    mask = np.array([True, True, True, True])
    st = V.forward_stats(d.close, d.high, d.low, d.close, mask, "long", [2], [0.02, 0.05])
    assert st.loc[2, "n"] == 2  # 只有第 0、1 天后面有满 2 天
    assert st.loc[2, "2%"] == 1.0  # 两个起点之后都见过 103
    assert st.loc[2, "5%"] == 0.0  # 第 0 天自己的 150 不算
    assert st.loc[2, "worst_median"] == pytest.approx(-0.05)  # 一个起点 0，一个 -10%


def test_long_and_short_are_mirror_images():
    d = _daily([100, 100, 100], high=[100, 104, 100], low=[100, 100, 97])
    mask = np.array([True, False, False])
    long = V.forward_stats(d.close, d.high, d.low, d.close, mask, "long", [2], [0.03, 0.05])
    short = V.forward_stats(d.close, d.high, d.low, d.close, mask, "short", [2], [0.03, 0.05])
    assert long.loc[2, "3%"] == 1.0 and long.loc[2, "5%"] == 0.0
    assert long.loc[2, "worst_median"] == pytest.approx(-0.03)
    assert short.loc[2, "3%"] == 1.0 and short.loc[2, "5%"] == 0.0
    assert short.loc[2, "worst_median"] == pytest.approx(-0.04)
    assert long.loc[2, "end_median"] == 0.0 and long.loc[2, "end_win"] == 0.0


def test_end_return_uses_close_n_days_later():
    d = _daily([100, 110, 121, 100])
    st = V.forward_stats(d.close, d.high, d.low, d.close, np.array([True, False, False, False]))
    # 默认周期 3、5、10、21：只有 3 天的够
    assert st.loc[3, "n"] == 1 and st.loc[3, "end_median"] == pytest.approx(0.0)
    assert st.loc[3, "20%"] == 1.0  # 途中到过 121
    assert st.loc[5, "n"] == 0 and np.isnan(st.loc[5, "1%"])


def test_by_band_groups_by_entry_level():
    d = _daily([10, 11, 30, 10, 11, 30, 10])
    t = V.by_band(d, bands=[(0, 12), (12, 1000)], side="long", horizon=2, targets=[0.5])
    assert list(t.index) == ["< 12", ">= 12"]
    assert t.loc["< 12", "n"] == 4 and t.loc["< 12", "50%"] == 1.0  # 低位买进后两天内都见过 30
    assert t.loc[">= 12", "n"] == 1 and t.loc[">= 12", "50%"] == 0.0


def test_fund_is_measured_with_its_own_prices():
    """按 VIX 的水平分组，但涨跌用基金自己的价格：VIX 回升，基金照样可以下跌。"""
    vix = _daily([11, 11, 15, 15, 15])
    fund = _daily([100, 98, 96, 94, 92])
    t = V.fund_by_band(fund, vix["close"], bands=[(0, 12)], side="long", horizon=2, targets=[0.01])
    assert t.loc["< 12", "n"] == 2
    assert t.loc["< 12", "1%"] == 0.0
    assert t.loc["< 12", "end_median"] < 0
    index = V.by_band(vix, bands=[(0, 12)], side="long", horizon=2, targets=[0.01])
    assert index.loc["< 12", "1%"] == 1.0


def test_fund_days_without_vix_are_dropped():
    vix = _daily([11, 11, 11])
    fund = _daily([100, 101, 102, 103, 104])  # 多出两天
    t = V.fund_by_band(fund, vix["close"], bands=[(0, 12)], horizon=1, targets=[0.005])
    assert t.loc["< 12", "n"] == 2


def test_half_life_of_known_process():
    rng = np.random.default_rng(0)
    x = np.zeros(20000)
    for i in range(1, len(x)):
        x[i] = 0.9 * x[i - 1] + rng.normal(0, 0.05)
    hl = V.half_life_days(_daily(np.exp(x + 3)))
    assert hl == pytest.approx(np.log(0.5) / np.log(0.9), rel=0.15)


def test_buy_and_hold_and_compare():
    f = _daily([100, 80, 50])
    assert V.buy_and_hold(f)["total"] == pytest.approx(-0.5)
    cmp = V.compare_daily(_daily([10, 11, 12]), _daily([10, 11.04, 13]))
    assert cmp["days"] == 3 and cmp["max_abs_diff"] == pytest.approx(1.0)
    assert cmp["share_within_0.05"] == pytest.approx(2 / 3)


def test_parse_yahoo_chart_drops_missing_days():
    data = {
        "chart": {
            "result": [
                {
                    "timestamp": [1704205800, 1704292200, 1704378600],  # 2024-01-02..04 09:30 纽约
                    "indicators": {
                        "quote": [
                            {
                                "open": [10.0, None, 12.0],
                                "high": [11.0, None, 13.0],
                                "low": [9.0, None, 11.0],
                                "close": [10.5, None, 12.5],
                            }
                        ]
                    },
                }
            ]
        }
    }
    d = V.parse_yahoo_chart(data)
    assert list(d.index) == [pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-04")]
    assert d["close"].to_list() == [10.5, 12.5]
    with pytest.raises(ValueError):
        V.parse_yahoo_chart({"chart": {"result": None}})


def test_yearly_returns_and_drawdown():
    idx = pd.DatetimeIndex(["2023-06-01", "2023-12-29", "2024-03-01", "2024-12-31"], name="date")
    c = pd.Series([100.0, 120.0, 60.0, 90.0], index=idx)
    f = pd.DataFrame({"open": c, "high": c, "low": c, "close": c})
    y = V.yearly_returns(f)
    assert y.loc[2023, "return"] == pytest.approx(0.2)
    assert y.loc[2024, "return"] == pytest.approx(-0.25)
    assert y.loc[2024, "max_drawdown"] == pytest.approx(0.0)  # 年内从 60 起算，没有回撤
    dd = V.drawdown_summary(f)
    assert dd["max_drawdown"] == pytest.approx(-0.5)
    assert str(dd["peak"]) == "2023-12-29" and str(dd["trough"]) == "2024-03-01"
    assert dd["worst_day"] == pytest.approx(-0.5)
