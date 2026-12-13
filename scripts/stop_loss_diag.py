# scripts/stop_loss_diag.py
"""止损诊断 + 交易级期望分解：把买入与卖出配对，先看止损卖出后的走势（是否卖在坑里），
再按卖出原因汇总每笔盈亏，回答"利润到底来自哪类出场"。（只读，需本地缓存）

    uv run python scripts/stop_loss_diag.py                    # 默认研究现任策略
    uv run python scripts/stop_loss_diag.py --horizons 5,10,20

口径：
- 配对按代码先进先出：broker 不允许对同一只股票加仓，所以每笔卖出都能对上一笔买入。
- 单笔盈亏 = 卖出成交价 / 买入成交价 - 1，含双边滑点、不含佣金税费（便于和行情比）。
- 期望分解是等权口径（每笔权重相同），未计交易成本；"合计"是该原因所有单笔盈亏的累加。
- 后续走势 = 卖出日收盘 → 第 h 个交易日收盘，用该股自己的日线（停牌自动跳过）。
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


def by_exit(pairs) -> list[dict]:
    """按卖出原因汇总每笔盈亏（等权、未计成本）：笔数、胜率、平均/中位盈亏、合计、平均持有天数。"""
    acc: dict[str, dict] = {}
    for b, s in pairs:
        if b.price <= 0:
            continue
        pnl = s.price / b.price - 1
        r = acc.setdefault(s.reason or "其他", {"n": 0, "win": 0, "pnls": [], "hold": []})
        r["n"] += 1
        r["win"] += pnl > 0
        r["pnls"].append(pnl)
        r["hold"].append((s.date - b.date).days)
    rows = [{"reason": k, "n": v["n"], "win": v["win"] / v["n"],
             "mean": statistics.fmean(v["pnls"]), "median": statistics.median(v["pnls"]),
             "total": sum(v["pnls"]), "hold": statistics.fmean(v["hold"])} for k, v in acc.items()]
    return sorted(rows, key=lambda r: -r["total"])


def _pct(v: float) -> str:
    return "—" if v != v else f"{v:+.2%}"


def diag(name: str, deps, horizons=(5, 10), out=sys.stdout) -> int:
    calendar, panel, names, industries, bench = deps
    strategy = load_strategy(name)
    for key in SEGMENTS:
        start, end = SPLITS[key]
        end = end or calendar.last()
        res = run_backtest(strategy, panel, names, calendar, start, end, bench, industries=industries)
        pairs = pair_fills(res.fills)
        st = stop_loss_stats(pairs, panel, horizons)
        print(f"\n[{key}] {start} ~ {end}　成交 {len(res.fills)} 笔　止损 {st['n']} 笔", file=out)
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
        rows = by_exit(pairs)
        print(f"\n{'卖出原因':<6}{'笔数':>6}{'胜率':>7}{'平均盈亏':>10}{'中位盈亏':>10}"
              f"{'合计':>9}{'平均持有':>9}", file=out)
        for r in rows:
            total = f"{r['total'] * 100:+.0f}pt"
            print(f"{r['reason']:<6}{r['n']:>6}{r['win']:>7.0%}{_pct(r['mean']):>10}"
                  f"{_pct(r['median']):>10}{total:>10}{r['hold']:>7.1f}日", file=out)
        print("（合计是单笔盈亏的累加，单位百分点；止盈盈亏由目标价规则决定，"
              "100% 胜率不代表选股能力）", file=out)
        n_all = sum(r["n"] for r in rows)
        print(f"全部 {n_all} 笔平均每笔 {_pct(sum(r['total'] for r in rows) / n_all if n_all else float('nan'))}"
              "（等权，未计交易成本）", file=out)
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
