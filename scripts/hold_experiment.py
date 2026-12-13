# scripts/hold_experiment.py
"""单参数结构对照：把现任策略的"到期卖出"天数从 5 改成 N（不改策略文件，只改 Pick.hold_days），
对比净收益、回撤、换手与成本，回答"减少换手能不能把成本转成净收益"。（只读，需本地缓存）

    uv run python scripts/hold_experiment.py                    # 默认 5 → 8
    uv run python scripts/hold_experiment.py --hold-days 10

这不是参数网格：只比较基准与一个候选，且理由来自成本审计（train 年均成本 5.09%、占净收益 50%）。
口径与 cost_audit 一致：成本 = 佣金税费 + 10bps 滑点估算，毛年化 = 净年化 + 年均成本（算术近似）。
只算 train / val；留出期数值按项目约定不外传。
"""
import argparse
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.backtest import run_backtest  # noqa: E402
from engine.evaluator import SPLITS  # noqa: E402
from engine.metrics import summarize  # noqa: E402
from scripts.cost_audit import by_year  # noqa: E402
from scripts.gate_overlay import SEGMENTS, _setup, default_strategy  # noqa: E402
from strategies.base import load_strategy  # noqa: E402


class HoldOverride:
    """只改到期天数，选股、止损、止盈完全沿用原策略。"""

    def __init__(self, strategy, hold_days: int):
        self._strategy = strategy
        self._hold = hold_days
        self.name = f"{strategy.name}@{hold_days}d"

    def select(self, view):
        return [replace(p, hold_days=self._hold) for p in self._strategy.select(view)]


def _stats(res, bench):
    """(指标, 年均成本, 年均双边成交额/净值)。成本与换手按年取算术均值。"""
    rows = by_year(res.fills, res.nav)
    cost = sum(r["total"] for r in rows) / len(rows) if rows else 0.0
    turnover = sum(r["turnover"] for r in rows) / len(rows) if rows else 0.0
    return summarize(res.nav, bench.loc[res.nav.index]), cost, turnover


def run(name: str, deps, hold_days: int = 8, out=sys.stdout) -> int:
    calendar, panel, names, industries, bench = deps
    base = load_strategy(name)
    variants = [("基准", base), (f"到期 {hold_days} 天", HoldOverride(base, hold_days))]
    for key in SEGMENTS:
        start, end = SPLITS[key]
        end = end or calendar.last()
        print(f"\n[{key}] {start} ~ {end}", file=out)
        print(f"{'口径':<12}{'年化':>9}{'夏普':>8}{'最大回撤':>10}{'年化超额':>10}"
              f"{'成交额/净值':>12}{'年均成本':>10}{'毛年化':>9}", file=out)
        for label, strat in variants:
            res = run_backtest(strat, panel, names, calendar, start, end, bench,
                               industries=industries)
            m, cost, turnover = _stats(res, bench)
            print(f"{label:<12}{m['ann_return']:>9.2%}{m['sharpe']:>8.2f}{m['max_dd']:>10.2%}"
                  f"{m['excess_ann']:>10.2%}{turnover:>11.1f}x{cost:>10.2%}"
                  f"{m['ann_return'] + cost:>9.2%}", file=out)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="到期持有天数单参数对照（只读）")
    ap.add_argument("--strategy", help="策略名；缺省用库里现任")
    ap.add_argument("--hold-days", type=int, default=8, help="候选到期天数，默认 8")
    args = ap.parse_args(argv)
    store, calendar, panel, names, industries, bench = _setup()
    return run(args.strategy or default_strategy(store), (calendar, panel, names, industries, bench),
               hold_days=args.hold_days)


if __name__ == "__main__":
    raise SystemExit(main())
