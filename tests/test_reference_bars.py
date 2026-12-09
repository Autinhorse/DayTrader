"""参考标的（指数，决策 0019）：配置、取样 bar 的存储格式、和现有聚合的配合。"""

from __future__ import annotations

from datetime import date, time

import pytest
from pydantic import ValidationError

from trader.config import load_universe
from trader.core.timeutil import NS_PER_SEC, ny_to_ns
from trader.core.trading_calendar import TradingCalendar
from trader.data.aggregate import aggregate_day
from trader.data.catalog import Catalog
from trader.data.history import HistoryService
from trader.data.reference_bars import sampled_to_store
from trader.data.store import BAR_SCHEMA, BarStore, fingerprint
from trader.data.validate import validate_day

CAL = TradingCalendar()
DAY = date(2026, 10, 15)


def _samples(start: int, values: list[float], step_s: int = 15):
    ts = [start + i * step_s * NS_PER_SEC for i in range(len(values))]
    return ts, values, values, values, values


def test_universe_references_are_not_tradable_symbols(tmp_path):
    f = tmp_path / "universe.yaml"
    f.write_text(
        "symbols: [SPY]\nreferences:\n  - {symbol: vix, sec_type: index, exchange: cboe}\n",
        encoding="utf-8",
    )
    u = load_universe(f)
    assert u.names == ["SPY"]  # 回测、实盘、Massive 下载用的清单里没有参考标的
    assert u.reference_names == ["VIX"]
    assert u.references[0].exchange == "CBOE"
    assert u.references[0].bar_seconds == 15


def test_universe_without_references_still_loads(tmp_path):
    f = tmp_path / "universe.yaml"
    f.write_text("symbols: [SPY]\n", encoding="utf-8")
    assert load_universe(f).references == []


def test_symbol_cannot_be_both_tradable_and_reference(tmp_path):
    f = tmp_path / "universe.yaml"
    f.write_text(
        "symbols: [VIX]\nreferences:\n  - {symbol: VIX, exchange: CBOE}\n", encoding="utf-8"
    )
    with pytest.raises(ValidationError):
        load_universe(f)


def test_sample_is_stamped_at_last_second_of_its_interval():
    """[t, t+15 秒) 的数值放在 t+14 秒那一行：这一行在 t+15 秒收盘，之前看不到。"""
    t0 = ny_to_ns(DAY, time(9, 30))
    df = sampled_to_store(*_samples(t0, [20.0, 20.5]), bar_seconds=15)
    assert dict(df.schema) == BAR_SCHEMA
    assert df["ts_start"].to_list() == [t0 + 14 * NS_PER_SEC, t0 + 29 * NS_PER_SEC]
    assert df["close"].to_list() == [20.0, 20.5]
    assert df["volume"].to_list() == [0.0, 0.0]
    assert df["vwap"].to_list() == [None, None]
    assert df["trades"].to_list() == [None, None]


def test_empty_and_duplicate_samples():
    assert sampled_to_store([], [], [], [], [], 15).is_empty()
    t0 = ny_to_ns(DAY, time(9, 30))
    df = sampled_to_store([t0, t0], [1.0, 2.0], [1.0, 2.0], [1.0, 2.0], [1.0, 2.0], 15)
    assert df["close"].to_list() == [2.0]  # 同一时刻保留后到的
    with pytest.raises(ValueError):
        sampled_to_store([t0], [1.0], [1.0], [1.0], [1.0], 0)


def test_minute_bars_match_the_samples_inside_each_minute():
    td = CAL.trading_day(DAY)
    values = [20.0, 20.4, 19.8, 20.1, 21.0, 21.0, 21.0, 20.9]  # 两分钟，每分钟 4 个数值
    df = sampled_to_store(*_samples(td.open, values), bar_seconds=15)
    assert validate_day(df, td).errors == {}
    out = aggregate_day(df, td, "1m", "rth")
    assert out["ts_start"].to_list() == [td.open, td.open + 60 * NS_PER_SEC]
    assert out["open"].to_list() == [20.0, 21.0]
    assert out["high"].to_list() == [20.4, 21.0]
    assert out["low"].to_list() == [19.8, 20.9]
    assert out["close"].to_list() == [20.1, 20.9]
    assert out["volume"].to_list() == [0.0, 0.0]


def test_history_serves_reference_symbol_without_official_minute_bars(tmp_path):
    td = CAL.trading_day(DAY)
    df = sampled_to_store(*_samples(td.open, [20.0 + i * 0.01 for i in range(40)]), bar_seconds=15)
    BarStore(tmp_path).write_day("VIX", DAY, df)
    catalog = Catalog(tmp_path / "catalog.sqlite")
    catalog.record("VIX", DAY, validate_day(df, td), fingerprint(df), 0, source="ibkr")
    try:
        bars = HistoryService(tmp_path, CAL, catalog).bars("VIX", "5m", td.open, td.close)
    finally:
        catalog.close()
    assert bars.height == 2
    assert bars["open"].to_list() == [20.0, 20.2]
    assert bars["close"].to_list() == [pytest.approx(20.19), pytest.approx(20.39)]
