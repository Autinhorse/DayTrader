"""参考标的（指数等，决策 0019）的取样 bar 转成 1 秒存储的格式。纯计算，不连接任何数据源。

指数不是成交出来的：数据源每隔固定时间发布一个数值（VIX 是 15 秒），
取到的每根 bar 只是区间里的那个数值。
存进 `data/bars/1s/` 时，每根取样 bar 变成一行，时间戳放在区间的**最后一秒**：
[t, t+15 秒) 的数值在 t+15 秒才算已知，放在 t+14 秒的那一行正好在 t+15 秒收盘，不会提前看到。
这一行仍落在原来的 15 秒格子里，所以聚合成 15 秒以上任何周期的结果和直接用取样 bar 聚合一样。
成交量记 0，vwap 和成交笔数为空。
"""

from __future__ import annotations

from collections.abc import Sequence

import polars as pl

from trader.core.timeutil import NS_PER_SEC
from trader.data.store import BAR_SCHEMA, empty_bars


def sampled_to_store(
    ts_start: Sequence[int],
    open_: Sequence[float],
    high: Sequence[float],
    low: Sequence[float],
    close: Sequence[float],
    bar_seconds: int,
) -> pl.DataFrame:
    """ts_start：取样 bar 的区间起点（UTC 纳秒）。返回按时间升序、时间戳不重复的存储格式。"""
    if bar_seconds < 1:
        raise ValueError("bar_seconds 必须 >= 1")
    if not ts_start:
        return empty_bars()
    shift = (bar_seconds - 1) * NS_PER_SEC
    n = len(ts_start)
    df = pl.DataFrame(
        {
            "ts_start": [t + shift for t in ts_start],
            "open": list(open_),
            "high": list(high),
            "low": list(low),
            "close": list(close),
            "volume": [0.0] * n,
            "vwap": [None] * n,
            "trades": [None] * n,
        },
        schema=BAR_SCHEMA,
    )
    return df.unique(subset="ts_start", keep="last").sort("ts_start")
