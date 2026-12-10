"""VIX 分析 notebook 的图（决策 0020）。每个函数返回 matplotlib Figure。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.figure import Figure

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

BLUE, ORANGE = "#2a78d6", "#eb6834"
INK, MUTED, GRID = "#0b0b0b", "#52514e", "#e4e3df"
SEQ = LinearSegmentedColormap.from_list("blue_seq", ["#f3f7fd", "#9ec5f4", "#2a78d6", "#0d366b"])


def pct_text(v: float) -> str:
    """涨跌幅；跌到只剩不到 1% 时多给几位小数，不显示成 -100%。"""
    return f"{v:+.0%}" if v > -0.99 else f"{v:+.3%}"


def _clean(ax: Any) -> None:
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=MUTED, length=0)
    ax.grid(axis="y", color=GRID, lw=0.6)
    ax.set_axisbelow(True)


def fig_history(daily: pd.DataFrame, title: str = "VIX 每日收盘") -> Figure:
    """收盘价（对数坐标），加上整段的中位数和 10% / 90% 分位线。"""
    c: Any = daily["close"]
    fig, ax = plt.subplots(figsize=(11, 4))
    ax.plot(c.index, c.to_numpy(), color=BLUE, lw=0.9)
    ax.set_yscale("log")
    ticks = [10, 12, 15, 20, 25, 30, 40, 60, 80]
    ax.set_yticks(ticks, [str(t) for t in ticks])
    ax.minorticks_off()
    for q, name in ((0.10, "10% 分位"), (0.50, "中位数"), (0.90, "90% 分位")):
        v = float(c.quantile(q))
        ax.axhline(v, color=MUTED, lw=0.8, ls="--" if q != 0.5 else "-")
        ax.annotate(
            f"{name} {v:.1f}",
            (1.0, v),
            xycoords=("axes fraction", "data"),
            xytext=(6, 0),
            textcoords="offset points",
            va="center",
            fontsize=9,
            color=MUTED,
        )
    ax.set_title(title, loc="left", color=INK)
    _clean(ax)
    ax.margins(x=0.01)
    fig.subplots_adjust(right=0.84)
    return fig


def fig_distribution(daily: pd.DataFrame, title: str = "VIX 收盘价分布") -> Figure:
    """收盘价落在每 1 点区间的天数占比（40 以上合并到最后一格），标出中位数。"""
    c = daily["close"].clip(upper=40.5)
    edges = np.arange(8, 42, 1)
    share, _ = np.histogram(c, bins=edges)
    share = share / len(c)
    fig, ax = plt.subplots(figsize=(11, 3.6))
    ax.bar(edges[:-1] + 0.5, share, width=0.9, color=BLUE)
    med = float(np.median(daily["close"].to_numpy()))
    ax.axvline(med, color=INK, lw=1)
    ax.annotate(
        f"中位数 {med:.1f}",
        (med, share.max()),
        xytext=(6, -2),
        textcoords="offset points",
        fontsize=9,
        color=INK,
    )
    ax.set_xticks([10, 15, 20, 25, 30, 35, 40.5], ["10", "15", "20", "25", "30", "35", "40 以上"])
    ax.yaxis.set_major_formatter(lambda v, _p: f"{v:.0%}")
    ax.set_xlabel("VIX 收盘", color=MUTED)
    ax.set_ylabel("天数占比", color=MUTED)
    ax.set_title(title, loc="left", color=INK)
    _clean(ax)
    return fig


def fig_touch_heatmaps(
    tables: Mapping[str, pd.DataFrame], targets: list[str], title: str
) -> Figure:
    """热力图（每行最多两张）：行是进场时 VIX 的水平，列是获利目标，格子是"途中碰到过"的比例。"""
    ncols = min(2, len(tables))
    nrows = -(-len(tables) // ncols)
    fig, axes = plt.subplots(
        nrows, ncols, figsize=(5.6 * ncols, 0.6 + 3.9 * nrows), sharey=True, squeeze=False
    )
    flat = list(axes.flat)
    for ax in flat[len(tables) :]:
        ax.set_visible(False)
    for k, (ax, (name, t)) in enumerate(zip(flat, tables.items(), strict=False)):
        vals = t[targets].to_numpy(dtype=float)
        ax.imshow(vals, cmap=SEQ, vmin=0, vmax=1, aspect="auto")
        ax.set_xticks(range(len(targets)), targets)
        ax.set_yticks(
            range(len(t)), [f"{b}  (n={int(n)})" for b, n in zip(t.index, t["n"], strict=True)]
        )
        for i in range(vals.shape[0]):
            for j in range(vals.shape[1]):
                if not np.isnan(vals[i, j]):
                    ax.text(
                        j,
                        i,
                        f"{vals[i, j]:.0%}",
                        ha="center",
                        va="center",
                        fontsize=9,
                        color="white" if vals[i, j] > 0.6 else INK,
                    )
        ax.set_title(name, loc="left", fontsize=10, color=INK)
        if k // ncols == nrows - 1:
            ax.set_xlabel("获利目标", color=MUTED)
        if k % ncols == 0:
            ax.set_ylabel("进场时 VIX 收盘", color=MUTED)
        ax.tick_params(colors=MUTED, length=0)
        for sp in ax.spines.values():
            sp.set_visible(False)
    fig.suptitle(title, x=0.01, ha="left", color=INK)
    fig.tight_layout()
    return fig


def fig_end_median(series: Mapping[str, pd.Series], title: str) -> Figure:
    """持有到期的涨跌中位数，按进场时 VIX 的水平分组；最多两组并排对比。"""
    names = list(series)
    bands = list(series[names[0]].index)
    x = np.arange(len(bands))
    w = 0.8 / len(names)
    fig, ax = plt.subplots(figsize=(11, 3.8))
    for k, (name, color) in enumerate(zip(names, (BLUE, ORANGE), strict=False)):
        ax.bar(
            x - 0.4 + w * (k + 0.5),
            series[name].to_numpy(dtype=float),
            width=w * 0.92,
            color=color,
            label=name,
        )
    ax.axhline(0, color=INK, lw=0.8)
    ax.set_xticks(x, [str(b) for b in bands])
    ax.yaxis.set_major_formatter(lambda v, _p: f"{v:+.0%}")
    ax.set_xlabel("进场时 VIX 收盘", color=MUTED)
    ax.set_title(title, loc="left", color=INK)
    if len(names) > 1:
        ax.legend(frameon=False, labelcolor=MUTED)
    _clean(ax)
    return fig


def fig_growth(funds: Mapping[str, pd.DataFrame], title: str) -> Figure:
    """一直持有：起点记为 1（对数坐标）。"""
    fig, ax = plt.subplots(figsize=(11, 3.8))
    for (name, f), color in zip(funds.items(), (BLUE, ORANGE), strict=False):
        g: Any = f["close"] / f["close"].iloc[0]
        ax.plot(g.index, g.to_numpy(), color=color, lw=1.4)
        ax.annotate(
            f"{name} {pct_text(float(g.iloc[-1]) - 1)}",
            (1.0, float(g.iloc[-1])),
            xycoords=("axes fraction", "data"),
            xytext=(6, 0),
            textcoords="offset points",
            va="center",
            fontsize=9,
            color=MUTED,
        )
    ax.set_yscale("log")
    ax.yaxis.set_major_formatter(lambda v, _p: f"{v:g}")
    ax.minorticks_off()
    ax.axhline(1, color=MUTED, lw=0.8)
    ax.set_title(title, loc="left", color=INK)
    _clean(ax)
    ax.margins(x=0.01)
    fig.subplots_adjust(right=0.84)
    return fig


def fig_positions(
    vix_close: Any, in_position: Any, entry_level: float, exit_level: float
) -> Figure:
    """VIX 收盘（对数坐标），底色标出持仓的日子，横线是进场和出场水平。"""
    v: Any = vix_close.reindex(in_position.index)
    fig, ax = plt.subplots(figsize=(11, 3.8))
    held = np.asarray(in_position, dtype=bool)
    ax.fill_between(
        v.index,
        0,
        1,
        where=held,
        transform=ax.get_xaxis_transform(),
        color=ORANGE,
        alpha=0.22,
        lw=0,
    )
    ax.plot(v.index, v.to_numpy(), color=BLUE, lw=0.9)
    ax.set_yscale("log")
    ticks = [10, 12, 15, 20, 25, 30, 40, 60, 80]
    ax.set_yticks(ticks, [str(t) for t in ticks])
    ax.minorticks_off()
    for level, name in ((entry_level, "进场"), (exit_level, "出场")):
        ax.axhline(level, color=MUTED, lw=0.8, ls="--")
        ax.annotate(
            f"{name} {level:g}",
            (1.0, level),
            xycoords=("axes fraction", "data"),
            xytext=(6, 0),
            textcoords="offset points",
            va="center",
            fontsize=9,
            color=MUTED,
        )
    ax.set_title("VIX 收盘和持仓的日子（橙色底色 = 持有基金）", loc="left", color=INK)
    _clean(ax)
    ax.margins(x=0.01)
    fig.subplots_adjust(right=0.9)
    return fig


def fig_trade_returns(
    trades: pd.DataFrame, title: str = "每笔交易的盈亏（按进场时间排列）"
) -> Figure:
    """每笔一根柱子：赚的蓝色，亏的橙色；横轴标进场年月。"""
    ret = trades["ret"].to_numpy(dtype=float)
    x = np.arange(len(ret))
    fig, ax = plt.subplots(figsize=(11, 3.6))
    ax.bar(x[ret >= 0], ret[ret >= 0], width=0.8, color=BLUE, label="赚")
    ax.bar(x[ret < 0], ret[ret < 0], width=0.8, color=ORANGE, label="亏")
    ax.axhline(0, color=INK, lw=0.8)
    labels = [pd.Timestamp(d).strftime("%y-%m") for d in trades["entry_date"]]
    ax.set_xticks(x, labels, rotation=90, fontsize=8)
    ax.yaxis.set_major_formatter(lambda v, _p: f"{v:+.0%}")
    ax.set_xlabel("进场年月", color=MUTED)
    ax.set_title(title, loc="left", color=INK)
    ax.legend(frameon=False, labelcolor=MUTED, ncols=2)
    _clean(ax)
    fig.tight_layout()
    return fig
