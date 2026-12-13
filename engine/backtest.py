"""逐日回放：t 日用 asof=t-1 的 DataView 选股，用 t 日 bar 撮合。"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from engine.broker import SimBroker
from engine.calendar import TradingCalendar
from engine.dataview import DataView
from engine.ledger import Account
from engine.metrics import summarize
from engine.types import Bar, Fill


log = logging.getLogger(__name__)

# 当日没有 bar 的原因（见 DayBars.gap）：只有 suspended 是真实行情，其余都意味着数据有问题
GAP_SUSPENDED = "suspended"  # 停牌：落在该股面板覆盖区间内的缺口
GAP_UNLISTED = "unlisted"    # 尚未上市或历史起点之前
GAP_MISSING = "missing"      # 数据缺失或退市：面板里其他股票还有数据，这只没有了
GAP_AFTER_END = "after_end"  # 整个面板都没有这天的数据（数据源未更新到这天）


@dataclass
class BacktestResult:
    nav: pd.Series
    fills: list[Fill]
    metrics: dict
    gaps: dict[str, int] = field(default_factory=dict)  # 持仓/候选当日无 bar 的次数，按原因分


_COLS = ["open", "high", "low", "close", "prev_close", "volume", "amount"]


def bars_for_day(panel: dict[str, pd.DataFrame], names: dict[str, str], d: date) -> dict[str, Bar]:
    """d 日有日线的股票的 Bar。昨收为 NaN 的行跳过（Part 3 的 load_panel 会把首行昨收填成开盘价，
    所以真实数据里一般不会出现；手工构造的面板首行常为 NaN）。"""
    ts = pd.Timestamp(d)
    out: dict[str, Bar] = {}
    for code, df in panel.items():
        if ts not in df.index:
            continue
        row = df.loc[ts]
        prev = float(row["prev_close"])
        if prev != prev:  # NaN：无昨收，跳过
            continue
        out[code] = Bar(code=code, date=d, open=float(row["open"]), high=float(row["high"]),
                        low=float(row["low"]), close=float(row["close"]), prev_close=prev,
                        volume=float(row["volume"]), amount=float(row["amount"]), name=names.get(code, ""))
    return out


def _ns(ts) -> np.ndarray:
    return np.asarray(ts, dtype="datetime64[ns]").view("int64")


class DayBars:
    """回测用的按日索引：一次性把面板转成数组，每天对每只股票只做一次二分查找。结果与 bars_for_day 相同。"""

    def __init__(self, panel: dict[str, pd.DataFrame], names: dict[str, str]):
        self._names = names
        # 面板截断到 end 后，晚于 end 上市的股票会是空表：它本来就没有任何一天能成交，直接跳过
        self._data = {code: (_ns(df.index.values), df[_COLS].to_numpy(dtype=float))
                      for code, df in panel.items() if len(df)}
        self._span = {code: (int(keys[0]), int(keys[-1])) for code, (keys, _) in self._data.items()}
        self._end = max((last for _, last in self._span.values()), default=-1)

    def get(self, d: date) -> dict[str, Bar]:
        t = _ns([pd.Timestamp(d).to_datetime64()])[0]
        out: dict[str, Bar] = {}
        for code, (keys, cols) in self._data.items():
            i = int(np.searchsorted(keys, t))  # 索引升序
            if i >= len(keys) or keys[i] != t:
                continue
            o, h, lo, c, pc, v, a = (float(x) for x in cols[i])
            if pc != pc:  # NaN：无昨收，跳过
                continue
            out[code] = Bar(code=code, date=d, open=o, high=h, low=lo, close=c, prev_close=pc,
                            volume=v, amount=a, name=self._names.get(code, ""))
        return out

    def gap(self, code: str, d: date) -> str | None:
        """d 日没有 bar 的原因，有 bar 时返回 None。

        覆盖区间内的缺口一定是停牌：日线数据源只给交易日，停牌日没有行；
        GAP_MISSING 涵盖抓数失败、退市和长期停牌（面板里看不到复牌行，无法区分），
        这些都会让持仓按旧收盘估值、买卖被静默跳过，所以单独计数、由调用方告警。
        """
        rec = self._data.get(code)
        if rec is None:
            return GAP_MISSING  # 面板里根本没有这只股票
        keys = rec[0]
        t = _ns([pd.Timestamp(d).to_datetime64()])[0]
        i = int(np.searchsorted(keys, t))
        if i < len(keys) and keys[i] == t:
            return None
        first, last = self._span[code]
        if first < t < last:
            return GAP_SUSPENDED
        if t < first:
            return GAP_UNLISTED
        return GAP_AFTER_END if t > self._end else GAP_MISSING


def run_backtest(strategy, panel, names, calendar: TradingCalendar, start: date, end: date,
                 benchmark_nav: pd.Series, capital: float = 500_000, max_picks: int = 5,
                 slippage_bps: float = 10.0, industries: dict[str, str] | None = None) -> BacktestResult:
    """nav 的第一个点是 start 前一交易日的期初资金，首日的建仓成本和涨跌因此计入指标。
    策略拿到的面板截断到 end：本段回测看不到之后（例如留出期）的任何数据。
    持仓与候选当日没有 bar 时，停牌（按最后收盘估值、不能成交）与数据缺失分开计数进 gaps，
    数据缺失会在末尾告警：它会让买卖静默跳过、净值失真。"""
    acct = Account(name=f"bt:{getattr(strategy, 'name', 'strategy')}", cash=float(capital))
    broker = SimBroker(slippage_bps=slippage_bps)
    last_close: dict[str, float] = {}
    gaps: dict[str, int] = {}
    bad_codes: dict[str, int] = {}  # 数据缺失/未更新涉及的代码 → 次数
    days = calendar.between(start, end)
    horizon = len(calendar.between(start, calendar.last()))
    panel = {c: df.loc[:pd.Timestamp(end)] for c, df in panel.items()}
    day_bars = DayBars(panel, names)
    dates = [calendar.prev_day(days[0])] + days if days else []
    navs: list[float] = [float(capital)] if days else []
    for i, t in enumerate(days):
        view = DataView(panel, names, asof=calendar.prev_day(t), industries=industries)
        picks = list(strategy.select(view))[:max_picks]
        # 持有期越过日历末尾的 pick 无法确定到期日，丢弃（t 之后还剩 horizon-1-i 个交易日）
        picks = [p for p in picks if p.hold_days <= horizon - 1 - i]
        bars = day_bars.get(t)
        broker.execute_day(acct, t, bars, picks, calendar, capital / max_picks, total_capital=capital)
        for code in {*acct.positions, *(p.code for p in picks)}:
            kind = day_bars.gap(code, t)
            if kind is None:
                continue
            gaps[kind] = gaps.get(kind, 0) + 1
            if kind in (GAP_MISSING, GAP_AFTER_END):
                bad_codes[code] = bad_codes.get(code, 0) + 1
        # 收盘价缺失（NaN）时沿用上一个有效收盘价，净值不会变成 NaN
        last_close.update({c: b.close for c, b in bars.items() if math.isfinite(b.close)})
        navs.append(acct.equity(last_close))
    if bad_codes:
        top = "、".join(f"{c}×{n}" for c, n in sorted(bad_codes.items(), key=lambda kv: -kv[1])[:5])
        log.warning("%s 回测：%d 次持仓/候选当日无日线且不是停牌（%s），按最后收盘估值、买卖被跳过，"
                    "结果可能失真", getattr(strategy, "name", "strategy"), sum(bad_codes.values()), top)
    nav = pd.Series(navs, index=pd.DatetimeIndex([pd.Timestamp(t) for t in dates]), dtype=float)
    bench = benchmark_nav.copy()
    bench.index = pd.to_datetime(bench.index)  # 兼容 date 对象索引
    bench = bench.sort_index().loc[pd.Timestamp(dates[0] if dates else start):pd.Timestamp(end)]
    return BacktestResult(nav=nav, fills=list(acct.trades), metrics=summarize(nav, bench), gaps=gaps)
