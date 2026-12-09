"""从 IBKR 下载参考标的（指数，例如 VIX）的历史数据（决策 0019）。只读，不包含任何下单代码。

连接本机 IB Gateway 的**模拟账户**端口（默认 4002），
按 `config/universe.yaml` 里 `references` 的设置，
每个交易日一个请求，取发布间隔（VIX 是 15 秒）的 bar，写进 `data/bars/1s/symbol=<代码>/`，
和其他标的一样能在图表、notebook 里使用。

已经下载过的日期会跳过，所以第一次补齐和以后每天更新是同一条命令：
    uv run python tools/ib_history.py
    uv run python tools/ib_history.py --symbols VIX --start 2024-01-02 --end 2026-12-08
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import threading
from datetime import UTC, date, time, timedelta
from pathlib import Path
from typing import Any

import polars as pl
from ib_async import IB, Contract, Index

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("TRADER_HOME", str(ROOT))

from trader.brokers.ibkr.api import check_paper_accounts, check_paper_port  # noqa: E402
from trader.config import ReferenceConfig, data_dir, load_universe  # noqa: E402
from trader.core.clock import WallClock  # noqa: E402
from trader.core.timeutil import from_ns, ny_date, ny_to_ns, to_ns  # noqa: E402
from trader.core.trading_calendar import TradingCalendar  # noqa: E402
from trader.data.catalog import Catalog  # noqa: E402
from trader.data.download import download_symbol  # noqa: E402
from trader.data.reference_bars import sampled_to_store  # noqa: E402
from trader.data.store import BarStore  # noqa: E402

DEFAULT_START = date(2024, 1, 2)
BAR_SIZE = {5: "5 secs", 10: "10 secs", 15: "15 secs", 30: "30 secs", 60: "1 min"}
REQUEST_TIMEOUT_S = 120
ATTEMPTS = 3


class IbHistoryError(Exception):
    pass


class IbHistorySource:
    """download_symbol 用的数据源：IB 的事件循环跑在单独的线程里，这里的方法可以从任何线程调用。"""

    def __init__(self, references: list[ReferenceConfig], port: int, client_id: int) -> None:
        check_paper_port(port)
        self.stop_event = threading.Event()
        self._refs = {r.symbol: r for r in references}
        self._port = port
        self._client_id = client_id
        self._contracts: dict[str, Contract] = {}
        self._ib: IB | None = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()

    def _run(self, coro: Any, timeout: float) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    def connect(self) -> None:
        self._run(self._connect(), 60)

    async def _connect(self) -> None:
        ib = IB()
        await ib.connectAsync("127.0.0.1", self._port, clientId=self._client_id, readonly=True)
        self._ib = ib
        check_paper_accounts(ib.managedAccounts())
        for ref in self._refs.values():
            details = await ib.reqContractDetailsAsync(Index(ref.symbol, ref.exchange, "USD"))
            if not details or details[0].contract is None:
                raise IbHistoryError(f"IBKR 找不到指数 {ref.symbol}（{ref.exchange}）")
            self._contracts[ref.symbol] = details[0].contract

    def close(self) -> None:
        if self._ib is not None:
            self._loop.call_soon_threadsafe(self._ib.disconnect)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)

    def bars_1s(self, symbol: str, day: date) -> pl.DataFrame:
        """某个纽约日期的全部取样 bar，转成 1 秒存储的格式。

        取不到数据算失败（下次重试），不算"这天没有数据"。
        """
        ref = self._refs[symbol]
        err = ""
        for attempt in range(ATTEMPTS):
            if self.stop_event.is_set():
                break
            try:
                rows = self._run(self._fetch(symbol, ref, day), REQUEST_TIMEOUT_S + 30)
            except Exception as e:  # noqa: BLE001  超时、断线：重试
                err = f"{type(e).__name__}: {e}"
                rows = []
            if rows:
                ts = [to_ns(b.date) for b in rows]
                keep = [i for i, t in enumerate(ts) if ny_date(t) == day]
                return sampled_to_store(
                    [ts[i] for i in keep],
                    [rows[i].open for i in keep],
                    [rows[i].high for i in keep],
                    [rows[i].low for i in keep],
                    [rows[i].close for i in keep],
                    ref.bar_seconds,
                )
            self.stop_event.wait(5 * (attempt + 1))
        raise IbHistoryError(f"IBKR 没有返回 {symbol} {day} 的数据 {err}".strip())

    def bars_1m(self, symbol: str, start: date, end: date) -> pl.DataFrame:
        raise NotImplementedError("参考标的没有官方 1 分钟 bar")

    async def _fetch(self, symbol: str, ref: ReferenceConfig, day: date) -> list[Any]:
        assert self._ib is not None
        # 请求"到这个时刻为止的 1 天"：取纽约当天最后一秒，换成 UTC
        end_utc = from_ns(ny_to_ns(day + timedelta(days=1), time(0, 0)), UTC)
        return await self._ib.reqHistoricalDataAsync(
            self._contracts[symbol],
            endDateTime=end_utc.strftime("%Y%m%d %H:%M:%S") + " UTC",
            durationStr="1 D",
            barSizeSetting=BAR_SIZE[ref.bar_seconds],
            whatToShow="TRADES",
            useRTH=False,
            formatDate=2,
            timeout=REQUEST_TIMEOUT_S,
        )


def main() -> int:
    p = argparse.ArgumentParser(description="从 IBKR 下载参考标的（指数）的历史数据，只连模拟端口")
    p.add_argument("--symbols", help="逗号分隔；默认 universe.yaml 里 references 的全部")
    p.add_argument(
        "--start", help=f"起始日期，默认 {DEFAULT_START}（已有数据时从最早的日期起补缺）"
    )
    p.add_argument("--end", help="结束日期，默认今天")
    p.add_argument("--port", type=int, default=4002)
    p.add_argument("--client-id", type=int, default=71)
    p.add_argument("--redownload", action="store_true", help="已下载的日期也重新下载")
    args = p.parse_args()

    references = load_universe().references
    if args.symbols:
        want = {s.strip().upper() for s in args.symbols.split(",") if s.strip()}
        unknown = want - {r.symbol for r in references}
        if unknown:
            sys.exit(f"不是 universe.yaml 里的参考标的：{sorted(unknown)}")
        references = [r for r in references if r.symbol in want]
    if not references:
        sys.exit("universe.yaml 里没有参考标的（references）")

    cal = TradingCalendar()
    clock = WallClock(lambda _e: None)
    catalog = Catalog(data_dir() / "catalog.sqlite")
    store = BarStore(data_dir(), "1s")
    end = date.fromisoformat(args.end) if args.end else ny_date(clock.now())
    source = IbHistorySource(references, args.port, args.client_id)
    failed = 0
    try:
        try:
            source.connect()
        except Exception as e:  # noqa: BLE001
            sys.exit(f"连接 IB Gateway（端口 {args.port}）失败：{type(e).__name__} {e}")
        for ref in references:
            start = date.fromisoformat(args.start) if args.start else DEFAULT_START
            res = download_symbol(
                source,
                store,
                catalog,
                cal,
                clock,
                ref.symbol,
                start,
                end,
                redownload=args.redownload,
                workers=1,  # IBKR 的历史数据请求有频率限制，一个一个来
                progress=_progress,
                source="ibkr",
            )
            failed += len(res.failed) + len(res.rejected)
    except KeyboardInterrupt:
        source.stop_event.set()
        print("已停止；已写入的日期不会丢失，再次运行会从缺的日期继续。")
        return 1
    finally:
        source.close()
        catalog.close()
    if failed:
        print(f"共有 {failed} 个交易日失败或被校验拒绝，再次运行同一命令会重试这些日期。")
    return 1 if failed else 0


def _progress(symbol: str, done: int, total: int) -> None:
    if done % 25 == 0 or done == total:
        print(f"  {symbol} {done}/{total}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
