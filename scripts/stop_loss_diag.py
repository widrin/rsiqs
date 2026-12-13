# scripts/stop_loss_diag.py
"""止损诊断：把买入与止损卖出配对，统计持有天数、止损时的实际亏损，以及止损后 5/10 个交易日
该股的走势——判断止损是"卖在坑里"还是替策略挡了下跌。（只读，需本地缓存）

    uv run python scripts/stop_loss_diag.py                    # 默认研究现任策略
    uv run python scripts/stop_loss_diag.py --horizons 5,10,20

口径：
- 配对按代码先进先出：broker 不允许对同一只股票加仓，所以每笔止损都能对上一笔买入。
- 实际亏损 = 卖出成交价 / 买入成交价 - 1，已含双边滑点与费用前价格（不含佣金税费，便于和行情比）。
- 后续走势 = 卖出日收盘 → 第 h 个交易日收盘，用该股自己的日线（停牌自动跳过），基准是卖出日收盘。
- 只算 train / val；留出期数值按项目约定不外传。
"""
import argparse
import statistics
import sys
from collections import defaultdict, deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd  # noqa: E402

from engine.backtest import run_backtest  # noqa: E402
from engine.evaluator import SPLITS  # noqa: E402
from scripts.gate_overlay import SEGMENTS, _setup, default_strategy  # noqa: E402
from strategies.base import load_strategy  # noqa: E402


def pair_fills(fills) -> list[tuple]:
    """按代码先进先出配对（买入, 卖出）。同一只股票在持仓期间不会被再次买入。"""
    waiting: dict[str, deque] = defaultdict(deque)
    pairs = []
    for f in sorted(fills, key=lambda x: x.date):  # 稳定排序：同日先卖后买的执行顺序保留
        if f.side == "BUY":
            waiting[f.code].append(f)
        elif waiting[f.code]:
            pairs.append((waiting[f.code].popleft(), f))
    return pairs


def forward_return(df: pd.DataFrame, sell_day, h: int, base: float) -> float | None:
    """卖出日收盘之后第 h 个交易日相对卖出日收盘的收益；数据不够（如临近回测末尾）返回 None。"""
    i = df.index.searchsorted(pd.Timestamp(sell_day))
    j = i + h
    return float(df["close"].iloc[j]) / base - 1 if j < len(df) else None


def stop_loss_stats(pairs, panel: dict[str, pd.DataFrame], horizons=(5, 10)) -> dict:
    """只统计 reason == 止损 的卖出。"""
    stops = [(b, s) for b, s in pairs if s.reason == "止损"]
    hold, pnl = [], []
    fwd: dict[int, list[float]] = {h: [] for h in horizons}
    for b, s in stops:
        hold.append((s.date - b.date).days)
        if b.price > 0:
            pnl.append(s.price / b.price - 1)
        df = panel.get(s.code)
        if df is None or df.empty:
            continue
        i = df.index.searchsorted(pd.Timestamp(s.date))
        if i >= len(df):
            continue
        base = float(df["close"].iloc[i])
        for h in horizons:
            r = forward_return(df, s.date, h, base)
            if r is not None:
                fwd[h].append(r)
    return {
        "n": len(stops), "hold": hold, "pnl": pnl,
        "fwd": {h: {"n": len(v), "mean": statistics.fmean(v) if v else float("nan"),
                    "median": statistics.median(v) if v else float("nan"),
                    "up": sum(1 for x in v if x > 0) / len(v) if v else float("nan")}
                for h, v in fwd.items()},
    }


def _pct(v: float) -> str:
    return "—" if v != v else f"{v:+.2%}"


def diag(name: str, deps, horizons=(5, 10), out=sys.stdout) -> int:
    calendar, panel, names, industries, bench = deps
    strategy = load_strategy(name)
    for key in SEGMENTS:
        start, end = SPLITS[key]
        end = end or calendar.last()
        res = run_backtest(strategy, panel, names, calendar, start, end, bench, industries=industries)
        st = stop_loss_stats(pair_fills(res.fills), panel, horizons)
        print(f"\n[{key}] {start} ~ {end}　止损 {st['n']} 笔", file=out)
        if not st["n"]:
            continue
        print(f"平均持有 {statistics.fmean(st['hold']):.1f} 自然日　"
              f"平均亏损 {_pct(statistics.fmean(st['pnl']))}　"
              f"中位亏损 {_pct(statistics.median(st['pnl']))}", file=out)
        print(f"{'止损后':<8}{'样本':>6}{'均值':>9}{'中位':>9}{'上涨占比':>9}", file=out)
        for h, v in st["fwd"].items():
            up = "—" if v["up"] != v["up"] else f"{v['up']:.0%}"
            print(f"{f'{h} 日':<8}{v['n']:>6}{_pct(v['mean']):>9}{_pct(v['median']):>9}{up:>9}",
                  file=out)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="止损诊断（只读）")
    ap.add_argument("--strategy", help="策略名；缺省用库里现任")
    ap.add_argument("--horizons", default="5,10", help="止损后观察的交易日数，逗号分隔，默认 5,10")
    args = ap.parse_args(argv)
    horizons = tuple(int(x) for x in args.horizons.split(",") if x.strip())
    store, calendar, panel, names, industries, bench = _setup()
    return diag(args.strategy or default_strategy(store),
                (calendar, panel, names, industries, bench), horizons)


if __name__ == "__main__":
    raise SystemExit(main())
