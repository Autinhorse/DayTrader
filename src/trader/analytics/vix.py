"""VIX 的水平分布和"在某个水平买进 / 卖出之后"的统计（决策 0020）。只属于研究版。

    d = load_vix_daily()                            # Cboe 日线，1990 年起
    level_summary(d)                                # 中位数、分位数
    time_in_bands(d, BANDS)                         # 各水平区间占多少天
    forward_stats(d.close, d.high, d.low, d.close, mask, side="long")
    by_band(d, BANDS, side="long", what="touch")    # 每个区间一行、每个目标一列

口径：
- 进场价是当天收盘价；之后 N 个交易日（不含当天）里，用每天的最高价 / 最低价判断有没有碰到目标。
- 做多的"获利 x%"：之后最高价 >= 进场价 × (1 + x)。做空：之后最低价 <= 进场价 × (1 - x)。
- 这是"途中碰到过"的比例，不是"到期时还有"的比例；到期时的涨跌另外给出（end_median、end_win）。
- 相邻日子的统计窗口互相重叠，样本不独立，比例的实际误差比天数看上去的大。

VIX 指数本身不能买卖。把同样的统计用在能买卖的基金（VIXY 等）上，才是实际能得到的结果：
`fund_by_band` 用 VIX 当天的水平分组，用基金自己的价格算涨跌。
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, cast

import numpy as np
import pandas as pd
import requests

from trader.config import data_dir, project_dir

CBOE_VIX_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"

Side = Literal["long", "short"]
Band = tuple[float, float]

# VIX 水平区间 [下限, 上限)
BANDS: tuple[Band, ...] = (
    (0, 12),
    (12, 14),
    (14, 16),
    (16, 18),
    (18, 20),
    (20, 25),
    (25, 30),
    (30, 40),
    (40, 1000),
)
HORIZONS: tuple[int, ...] = (3, 5, 10, 21)  # 交易日：3 天、一周、两周、一个月
TARGETS: tuple[float, ...] = (0.01, 0.02, 0.03, 0.05, 0.10, 0.20)


def band_label(band: Band) -> str:
    lo, hi = band
    if lo <= 0:
        return f"< {hi:g}"
    if hi >= 1000:
        return f">= {lo:g}"
    return f"{lo:g}–{hi:g}"


def reference_dir() -> Path:
    return data_dir() / "reference"


def parse_cboe_csv(text: str) -> pd.DataFrame:
    """Cboe 的 VIX_History.csv：列 DATE,OPEN,HIGH,LOW,CLOSE，日期是 月/日/年。"""
    raw = pd.read_csv(io.StringIO(text))
    raw.columns = [c.strip().lower() for c in raw.columns]
    out = raw[["open", "high", "low", "close"]].astype(float)
    out.index = pd.DatetimeIndex(pd.to_datetime(raw["date"], format="%m/%d/%Y"), name="date")
    return cast(pd.DataFrame, out.sort_index())


def load_vix_daily(refresh: bool = False) -> pd.DataFrame:
    """VIX 日线（Cboe 官网，1990 年起）。第一次下载后存在 data/reference/，refresh=True 重新下载。

    1992 年以前只有收盘价（开高低收相同），"途中碰到"的统计在那两年偏低，影响很小。
    """
    path = reference_dir() / "vix_daily_cboe.csv"
    if refresh or not path.exists():
        resp = requests.get(CBOE_VIX_URL, timeout=60, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        parse_cboe_csv(resp.text)  # 格式不对就在这里报错，不覆盖旧文件
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(resp.text, encoding="utf-8")
    return parse_cboe_csv(path.read_text(encoding="utf-8"))


def load_fund_daily(symbol: str, start: str = "2015-01-01", refresh: bool = False) -> pd.DataFrame:
    """基金（VIXY、SVXY 等）的复权日线，来自 Massive（套餐只有最近 5 年）。存在 data/reference/。

    用复权价：这些基金经常合股，不复权的价格在合股日会跳变。
    """
    from trader.data.massive import BASE_URL, MassiveClient, find_api_key

    sym = symbol.upper()
    path = reference_dir() / f"daily_{sym}.parquet"
    if refresh or not path.exists():
        key = find_api_key(project_dir())
        if not key:
            raise RuntimeError("找不到 Massive API key：请在 .env 中写 MASSIVE_API_KEY=...")
        today = pd.Timestamp.now(tz="America/New_York").date().isoformat()
        data = MassiveClient(key).get_json(
            f"{BASE_URL}/v2/aggs/ticker/{sym}/range/1/day/{start}/{today}",
            {"adjusted": "true", "sort": "asc", "limit": 50000},
        )
        rows = data.get("results") or []
        if not rows:
            raise RuntimeError(f"Massive 没有返回 {sym} 的日线")
        idx = pd.to_datetime([r["t"] for r in rows], unit="ms", utc=True)
        df = pd.DataFrame(
            {
                "open": [float(r["o"]) for r in rows],
                "high": [float(r["h"]) for r in rows],
                "low": [float(r["l"]) for r in rows],
                "close": [float(r["c"]) for r in rows],
            },
            index=pd.DatetimeIndex(
                cast(Any, idx).tz_convert("America/New_York").tz_localize(None).normalize(),
                name="date",
            ),
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(path)
    return pd.read_parquet(path)


YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"


def parse_yahoo_chart(data: dict[str, Any]) -> pd.DataFrame:
    """Yahoo 图表接口的 JSON 转成日线（开高低收已按拆股、合股复权）。缺数据的日子丢掉。"""
    res = (data.get("chart") or {}).get("result") or []
    if not res or not res[0].get("timestamp"):
        raise ValueError("Yahoo 没有返回数据")
    quote = res[0]["indicators"]["quote"][0]
    idx: Any = pd.to_datetime(res[0]["timestamp"], unit="s", utc=True)
    df = pd.DataFrame(
        {k: pd.Series(quote[k], dtype=float) for k in ("open", "high", "low", "close")}
    )
    df.index = pd.DatetimeIndex(
        idx.tz_convert("America/New_York").tz_localize(None).normalize(), name="date"
    )
    return cast(pd.DataFrame, df.dropna().sort_index())


def load_fund_daily_long(symbol: str, refresh: bool = False) -> pd.DataFrame:
    """基金上市以来的复权日线，来自 Yahoo（非官方接口，免费）。存在 data/reference/。

    Massive 套餐只有最近 5 年；要看 2018 年 2 月、2020 年 3 月这些时期只能用这个来源。
    两个来源重合的日子用 `compare_daily` 核对。
    """
    sym = symbol.upper()
    path = reference_dir() / f"daily_{sym}_yahoo.parquet"
    if refresh or not path.exists():
        resp = requests.get(
            YAHOO_CHART_URL.format(symbol=sym),
            params={"period1": 0, "period2": 4102444800, "interval": "1d", "events": "split"},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=60,
        )
        resp.raise_for_status()
        df = parse_yahoo_chart(resp.json())
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(path)
    return pd.read_parquet(path)


def yearly_returns(fund: pd.DataFrame) -> pd.DataFrame:
    """每年的涨跌（年末收盘 / 上年末收盘 - 1；第一年从第一天算起）和年内最大回撤。"""
    c: Any = fund["close"]
    last = c.groupby(c.index.year).last()
    prev = last.shift(1)
    prev.iloc[0] = c.iloc[0]
    out = pd.DataFrame({"return": last / prev - 1})
    out["max_drawdown"] = [float((g / g.cummax() - 1).min()) for _, g in c.groupby(c.index.year)]
    out.index.name = "year"
    return out


def drawdown_summary(fund: pd.DataFrame) -> pd.Series:
    """整段的最大回撤（从最高点跌了多少）和它的起止日期，以及最差的单日。"""
    c: Any = fund["close"]
    dd: Any = c / c.cummax() - 1
    trough = dd.idxmin()
    peak = c.loc[:trough].idxmax()
    day: Any = c.pct_change()
    return pd.Series(
        {
            "max_drawdown": float(dd.min()),
            "peak": peak.date(),
            "trough": trough.date(),
            "worst_day": float(day.min()),
            "worst_day_date": day.idxmin().date(),
        }
    )


# ---------- 水平分布 ----------


def level_summary(daily: pd.DataFrame) -> pd.Series:
    """收盘价的分布：天数、最低、各分位数、最高、平均。"""
    c: Any = daily["close"]
    q: Any = c.quantile([0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95])
    out = {
        "days": float(len(c)),
        "min": float(c.min()),
        **{f"p{round(float(k) * 100):02d}": float(v) for k, v in q.items()},
        "max": float(c.max()),
        "mean": float(c.mean()),
    }
    return pd.Series(out)


def time_in_bands(daily: pd.DataFrame, bands: Sequence[Band] = BANDS) -> pd.DataFrame:
    """每个水平区间占多少天（按收盘价）。"""
    c = daily["close"].to_numpy()
    rows = []
    for b in bands:
        n = int(((c >= b[0]) & (c < b[1])).sum())
        rows.append({"band": band_label(b), "days": n, "share": n / len(c) if len(c) else np.nan})
    return pd.DataFrame(rows).set_index("band")


def half_life_days(daily: pd.DataFrame) -> float:
    """偏离长期水平后，平均多少个交易日回去一半（对 log 收盘价做一阶自回归）。"""
    x = np.log(daily["close"].to_numpy())
    if len(x) < 3:
        return float("nan")
    a, b = x[:-1] - x[:-1].mean(), x[1:] - x[1:].mean()
    phi = float((a * b).sum() / (a * a).sum())
    if not 0 < phi < 1:
        return float("nan")
    return float(np.log(0.5) / np.log(phi))


# ---------- 进场之后 ----------


def _future_extreme(values: np.ndarray, n: int, kind: Literal["max", "min"]) -> np.ndarray:
    """out[t] = values[t+1 .. t+n] 的最大（最小）值；后面不够 n 天的位置是 nan。"""
    out = np.full(len(values), np.nan)
    if len(values) <= n:
        return out
    win = np.lib.stride_tricks.sliding_window_view(values[1:], n)
    ext = win.max(axis=1) if kind == "max" else win.min(axis=1)
    out[: len(ext)] = ext
    return out


def forward_stats(
    entry: Any,
    high: Any,
    low: Any,
    close: Any,
    mask: Any,
    side: Side = "long",
    horizons: Sequence[int] = HORIZONS,
    targets: Sequence[float] = TARGETS,
) -> pd.DataFrame:
    """mask 为真的日子按 entry 进场，之后 N 个交易日的统计。每个 N 一行。

    列：n（样本数）、各目标碰到的比例（"1%" 等）、
    end_median / end_win（持有满 N 天时的涨跌中位数、赚钱的比例，已按方向取正负）、
    worst_median / worst_p90（途中对你最不利的幅度：中位数、最坏的十分之一起点）。
    """
    e = np.asarray(entry, dtype=float)
    hi, lo, c = (np.asarray(s, dtype=float) for s in (high, low, close))
    m = np.asarray(mask, dtype=bool)
    rows = []
    for n in horizons:
        fmax, fmin = _future_extreme(hi, n, "max"), _future_extreme(lo, n, "min")
        end = np.full(len(c), np.nan)
        if len(c) > n:
            end[:-n] = c[n:]
        ok = m & ~np.isnan(fmax) & ~np.isnan(e)
        best = (fmax / e - 1) if side == "long" else (1 - fmin / e)
        worst = (fmin / e - 1) if side == "long" else (1 - fmax / e)
        final = (end / e - 1) if side == "long" else (1 - end / e)
        k = int(ok.sum())
        row: dict[str, float] = {"horizon": n, "n": k}
        for x in targets:
            row[f"{x:.0%}"] = float((best[ok] >= x).mean()) if k else np.nan
        row["end_median"] = float(np.median(final[ok])) if k else np.nan
        row["end_win"] = float((final[ok] > 0).mean()) if k else np.nan
        row["worst_median"] = float(np.median(worst[ok])) if k else np.nan
        row["worst_p90"] = float(np.quantile(worst[ok], 0.10)) if k else np.nan
        rows.append(row)
    return pd.DataFrame(rows).set_index("horizon")


def band_mask(level: Any, band: Band) -> Any:
    return (level >= band[0]) & (level < band[1])


def by_band(
    daily: pd.DataFrame,
    bands: Sequence[Band] = BANDS,
    side: Side = "long",
    horizon: int = 10,
    targets: Sequence[float] = TARGETS,
) -> pd.DataFrame:
    """VIX 指数本身：收盘价落在每个区间的日子进场，持有 horizon 天的统计。每个区间一行。"""
    return fund_by_band(daily, daily["close"], bands, side, horizon, targets)


def fund_by_band(
    fund: pd.DataFrame,
    vix_close: Any,
    bands: Sequence[Band] = BANDS,
    side: Side = "long",
    horizon: int = 10,
    targets: Sequence[float] = TARGETS,
) -> pd.DataFrame:
    """按 VIX 当天收盘的水平分组，买卖的是 fund（用它自己的价格算涨跌）。只用两边都有数据的日子。"""
    level: Any = vix_close.reindex(fund.index)
    f: Any = fund[level.notna()]
    level = level[level.notna()]
    rows = []
    for b in bands:
        st = forward_stats(
            f["close"],
            f["high"],
            f["low"],
            f["close"],
            band_mask(level, b),
            side,
            [horizon],
            targets,
        )
        rows.append(st.iloc[0].rename(band_label(b)))
    out = pd.DataFrame(rows)
    out.index.name = "band"
    out["n"] = out["n"].astype(int)
    return out


def buy_and_hold(fund: pd.DataFrame) -> pd.Series:
    """一直持有的结果：总涨跌、年化、同期起止日期。"""
    c: Any = fund["close"]
    years = (c.index[-1] - c.index[0]).days / 365.25
    total = float(c.iloc[-1] / c.iloc[0] - 1)
    return pd.Series(
        {
            "start": c.index[0].date(),
            "end": c.index[-1].date(),
            "total": total,
            "annual": (1 + total) ** (1 / years) - 1 if years > 0 else np.nan,
        }
    )


def compare_daily(a: pd.DataFrame, b: pd.DataFrame) -> pd.Series:
    """两个来源的日线收盘价对比（核对数据用）：共同天数、差的中位数和最大值（绝对值）。"""
    j: Any = pd.concat({"a": a["close"], "b": b["close"]}, axis=1).dropna()
    diff = (j["a"] - j["b"]).abs()
    return pd.Series(
        {
            "days": float(len(j)),
            "median_abs_diff": float(diff.median()) if len(j) else np.nan,
            "max_abs_diff": float(diff.max()) if len(j) else np.nan,
            "share_within_0.05": float((diff <= 0.05).mean()) if len(j) else np.nan,
        }
    )
