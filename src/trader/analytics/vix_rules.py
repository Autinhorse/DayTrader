"""日线规则回测：VIX 高位时买进做空波动率的基金（SVXY），VIX 回落后卖出（决策 0021）。只属于研究版。

    p = RuleParams(entry_level=25, exit_level=18, stop=0.15)
    r = run(fund, vix_close, p)        # fund：基金复权日线；vix_close：VIX 日线收盘
    r.trades; r.equity                 # 每笔交易；每天的净值
    summary(r)                         # 笔数、胜率、年化、最大回撤……
    grid(fund, vix_close, ...)         # 一组参数各跑一遍

这是日线级别的快速模拟，不经过交易引擎（引擎是日内 1 秒 bar 的），只用来判断规则值不值得继续做。

规则和成交假设：
- 信号只用当天收盘后已知的数据（VIX 收盘在 16:15 才出来），**第二天开盘价**成交，不会用到未来数据。
- 进场：空仓时，VIX 收盘 >= entry_level；
  confirm=True 时还要求当天 VIX 收盘低于前一天（开始回落才进）。
- 出场，先到先算：
  1. 止损（stop 不为空）：基金跌到 进场价 × (1 - stop)。当天开盘已经低于止损价就按开盘价成交
     （跳空时亏损会超过设定的止损），否则按止损价成交。
  2. VIX 收盘 <= exit_level：第二天开盘卖出。
  3. 持有满 max_hold 个交易日：第二天开盘卖出。
- 止损之后 cooldown 个交易日内不再进场。
- 每次买卖各扣 cost（按成交金额的比例，含价差和滑点）。同一时间只有一笔持仓，投入净值的 size 比例。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np
import pandas as pd


@dataclass(frozen=True, slots=True)
class RuleParams:
    entry_level: float = 25.0  # VIX 收盘 >= 这个水平才考虑进场
    exit_level: float = 18.0  # VIX 收盘 <= 这个水平就出场
    confirm: bool = False  # True：VIX 当天收盘低于前一天才进场
    stop: float | None = 0.15  # 止损幅度（相对进场价）；None 不设止损
    max_hold: int = 63  # 最多持有的交易日数（约三个月）
    cooldown: int = 5  # 止损后多少个交易日内不进场
    cost: float = 0.0005  # 每次买卖的成本（0.05%）
    size: float = 1.0  # 每笔投入净值的比例

    def __post_init__(self) -> None:
        if self.exit_level >= self.entry_level:
            raise ValueError("exit_level 必须低于 entry_level")
        if self.stop is not None and not 0 < self.stop < 1:
            raise ValueError("stop 必须在 0 和 1 之间")
        if self.max_hold < 1 or self.cooldown < 0 or self.cost < 0 or not 0 < self.size <= 1:
            raise ValueError("max_hold、cooldown、cost、size 的取值不合理")


@dataclass(frozen=True, slots=True)
class RuleResult:
    params: RuleParams
    trades: pd.DataFrame  # 每笔一行
    equity: pd.Series  # 每天收盘的净值，起点 1
    in_position: pd.Series  # 每天收盘时是否持仓


TRADE_COLUMNS = [
    "entry_date",
    "exit_date",
    "days",
    "entry_price",
    "exit_price",
    "ret",
    "worst",
    "vix_entry",
    "vix_exit",
    "reason",
]


def align(fund: pd.DataFrame, vix_close: Any) -> tuple[Any, Any]:
    """只保留基金和 VIX 都有数据的日子。"""
    v: Any = vix_close.reindex(fund.index)
    keep = v.notna()
    return fund[keep], v[keep]


def run(fund: pd.DataFrame, vix_close: Any, params: RuleParams | None = None) -> RuleResult:
    p = params or RuleParams()
    f, v = align(fund, vix_close)
    idx: Any = f.index
    o, hi, lo, c = (f[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    vix = np.asarray(v, dtype=float)
    n = len(c)
    daily = np.zeros(n)  # 持仓部分每天的涨跌（未乘 size）
    held = np.zeros(n, dtype=bool)
    trades: list[dict[str, Any]] = []

    pending_entry = False  # 前一天收盘发出了进场信号
    pending_exit = ""  # 前一天收盘发出了出场信号（原因）
    in_pos = False
    entry_i = 0
    entry_px = 0.0  # 含成本的买入价
    raw_entry = 0.0  # 不含成本的买入价（算止损价用）
    worst = 0.0
    blocked_until = -1

    def close_trade(i: int, px: float, reason: str) -> None:
        nonlocal in_pos
        net = px * (1 - p.cost)
        trades.append(
            {
                "entry_date": idx[entry_i],
                "exit_date": idx[i],
                "days": i - entry_i,
                "entry_price": raw_entry,
                "exit_price": px,
                "ret": net / entry_px - 1,
                "worst": worst,
                "vix_entry": vix[entry_i - 1] if entry_i > 0 else np.nan,
                "vix_exit": vix[i - 1] if reason in ("vix", "time") and i > 0 else vix[i],
                "reason": reason,
            }
        )
        prev = entry_px if i == entry_i else c[i - 1]
        daily[i] = net / prev - 1
        in_pos = False

    for i in range(n):
        if in_pos and pending_exit:
            close_trade(i, o[i], pending_exit)
            pending_exit = ""
        elif pending_entry and not in_pos:
            in_pos, entry_i, raw_entry = True, i, o[i]
            entry_px = o[i] * (1 + p.cost)
            worst = 0.0
        pending_entry = False

        if in_pos:
            worst = min(worst, lo[i] / raw_entry - 1)
            stop_px = raw_entry * (1 - p.stop) if p.stop is not None else -np.inf
            if i > entry_i and o[i] <= stop_px:
                close_trade(i, o[i], "stop")
                blocked_until = i + p.cooldown
            elif lo[i] <= stop_px:
                close_trade(i, stop_px, "stop")
                blocked_until = i + p.cooldown
            else:
                daily[i] = c[i] / (entry_px if i == entry_i else c[i - 1]) - 1
                held[i] = True
                if i == n - 1:
                    close_trade(i, c[i], "end")  # 数据结束时还没出场：按最后的收盘价算
                    held[i] = True
                elif vix[i] <= p.exit_level:
                    pending_exit = "vix"
                elif i - entry_i + 1 >= p.max_hold:
                    pending_exit = "time"
        can_enter = not in_pos and i < n - 1 and i >= blocked_until
        falling = i > 0 and vix[i] < vix[i - 1]
        if can_enter and vix[i] >= p.entry_level and (falling or not p.confirm):
            pending_entry = True

    equity = pd.Series(np.cumprod(1 + p.size * daily), index=idx, name="equity")
    return RuleResult(
        params=p,
        trades=pd.DataFrame(trades, columns=TRADE_COLUMNS),
        equity=equity,
        in_position=pd.Series(held, index=idx, name="in_position"),
    )


def max_drawdown(equity: Any) -> float:
    e = np.asarray(equity, dtype=float)
    if len(e) == 0:
        return float("nan")
    return float((e / np.maximum.accumulate(e) - 1).min())


def summary(r: RuleResult, start: str | None = None, end: str | None = None) -> pd.Series:
    """整段或 [start, end] 之内的结果。交易按进场日期归入；净值按这段时间重新从 1 算。"""
    t, eq, held = r.trades, r.equity, r.in_position
    if start or end:
        eq = eq.loc[start:end]
        held = held.loc[start:end]
        lo = pd.Timestamp(start) if start else pd.Timestamp.min
        hi = pd.Timestamp(end) if end else pd.Timestamp.max
        t = t[(t["entry_date"] >= lo) & (t["entry_date"] <= hi)]
    ret: Any = t["ret"]
    k = len(t)
    if len(eq) > 1:
        first: Any = eq.index[0]
        last: Any = eq.index[-1]
        years = (last - first).days / 365.25
        rel = np.asarray(eq, dtype=float)
        total = float(rel[-1] / rel[0] - 1)  # 这段第一天收盘的净值作为起点
        annual = (1 + total) ** (1 / years) - 1 if years > 0 and total > -1 else float("nan")
    else:
        total, annual = float("nan"), float("nan")
    return pd.Series(
        {
            "trades": float(k),
            "win_rate": float((ret > 0).mean()) if k else np.nan,
            "avg_ret": float(ret.mean()) if k else np.nan,
            "median_ret": float(ret.median()) if k else np.nan,
            "best": float(ret.max()) if k else np.nan,
            "worst": float(ret.min()) if k else np.nan,
            "avg_days": float(np.mean(np.asarray(t["days"], dtype=float))) if k else np.nan,
            "stops": float((t["reason"] == "stop").sum()),
            "exposure": float(np.asarray(held, dtype=bool).mean()) if len(held) else np.nan,
            "total": total,
            "annual": annual,
            "max_drawdown": max_drawdown(eq),
        }
    )


def grid(
    fund: pd.DataFrame,
    vix_close: Any,
    entry_levels: Sequence[float],
    exit_levels: Sequence[float],
    stops: Sequence[float | None],
    confirms: Sequence[bool] = (False,),
    base: RuleParams | None = None,
    start: str | None = None,
    end: str | None = None,
) -> pd.DataFrame:
    """每组参数跑一遍，一行一组。exit_level >= entry_level 的组合跳过。"""
    b = base or RuleParams()
    rows = []
    for confirm in confirms:
        for entry in entry_levels:
            for exit_ in exit_levels:
                if exit_ >= entry:
                    continue
                for stop in stops:
                    p = replace(b, entry_level=entry, exit_level=exit_, stop=stop, confirm=confirm)
                    s = summary(run(fund, vix_close, p), start, end)
                    rows.append(
                        {
                            "entry": entry,
                            "exit": exit_,
                            "stop": np.nan if stop is None else stop,
                            "confirm": confirm,
                            **s.to_dict(),
                        }
                    )
    return pd.DataFrame(rows)


def hold_summary(fund: pd.DataFrame, start: str | None = None, end: str | None = None) -> pd.Series:
    """一直持有基金，同样口径的结果（对照用）。"""
    c: Any = fund["close"].loc[start:end]
    first: Any = c.index[0]
    last: Any = c.index[-1]
    years = (last - first).days / 365.25
    total = float(c.iloc[-1] / c.iloc[0] - 1)
    return pd.Series(
        {
            "total": total,
            "annual": (1 + total) ** (1 / years) - 1 if years > 0 else np.nan,
            "max_drawdown": max_drawdown(c),
            "exposure": 1.0,
        }
    )
