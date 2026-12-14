# scripts/target_experiment.py
"""单参数结构对照：把目标位距离整体放大 m 倍（默认 1.2，即 3σ→3.6σ，约 +15%→+18%），
看盈亏比提升能否盖过止盈笔数下降。（只读，需本地缓存）

    uv run python scripts/target_experiment.py                   # 默认 m=1.2
    uv run python scripts/target_experiment.py --target-mult 1.4

重建基准价：现任策略按 target = close×(1+3σ)、stop = close×(1-1.5σ) 构造（盈亏比固定 2:1），
所以 close = (target + 2×stop) / 3；新目标 = close + (target - close) × m。不改策略文件。
这不是参数网格：只比较基准与一个候选，理由来自交易级期望分解（止盈止损几乎对冲，期望仅 +0.62pt/笔）。
只算 train / val；留出期数值按项目约定不外传。
"""
import argparse
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.backtest import run_backtest  # noqa: E402
from engine.evaluator import SPLITS  # noqa: E402
from scripts.cost_audit import by_reason  # noqa: E402
from scripts.gate_overlay import SEGMENTS, _setup, default_strategy  # noqa: E402
from scripts.hold_experiment import _stats  # noqa: E402
from strategies.base import load_strategy  # noqa: E402


class TargetScale:
    """只放大目标位距离，选股、止损、持有天数完全沿用原策略。"""

    def __init__(self, strategy, mult: float):
        self._strategy = strategy
        self._mult = mult
        self.name = f"{strategy.name}@target×{mult:g}"

    def select(self, view):
        out = []
        for p in self._strategy.select(view):
            close = (p.target + 2.0 * p.stop) / 3.0  # 由 2:1 盈亏比反推建仓基准价
            out.append(replace(p, target=round(close + (p.target - close) * self._mult, 2)))
        return out


def _exits(res) -> dict[str, int]:
    return {r["reason"]: r["count"] for r in by_reason(res.fills) if r["side"] == "SELL"}


def run(name: str, deps, mult: float = 1.2, out=sys.stdout) -> int:
    calendar, panel, names, industries, bench = deps
    base = load_strategy(name)
    variants = [("基准", base), (f"目标 ×{mult:g}", TargetScale(base, mult))]
    for key in SEGMENTS:
        start, end = SPLITS[key]
        end = end or calendar.last()
        print(f"\n[{key}] {start} ~ {end}", file=out)
        print(f"{'口径':<12}{'年化':>9}{'夏普':>8}{'最大回撤':>10}{'年化超额':>10}"
              f"{'成交额/净值':>12}{'年均成本':>10}{'毛年化':>9}{'止盈/到期/止损':>16}", file=out)
        for label, strat in variants:
            res = run_backtest(strat, panel, names, calendar, start, end, bench,
                               industries=industries)
            m, cost, turnover = _stats(res, bench)
            e = _exits(res)
            tail = f"{e.get('止盈', 0)}/{e.get('到期', 0)}/{e.get('止损', 0)}"
            print(f"{label:<12}{m['ann_return']:>9.2%}{m['sharpe']:>8.2f}{m['max_dd']:>10.2%}"
                  f"{m['excess_ann']:>10.2%}{turnover:>11.1f}x{cost:>10.2%}"
                  f"{m['ann_return'] + cost:>9.2%}{tail:>16}", file=out)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="目标位单参数对照（只读）")
    ap.add_argument("--strategy", help="策略名；缺省用库里现任")
    ap.add_argument("--target-mult", type=float, default=1.2,
                    help="目标距离放大倍数，默认 1.2（3σ→3.6σ）")
    args = ap.parse_args(argv)
    store, calendar, panel, names, industries, bench = _setup()
    return run(args.strategy or default_strategy(store),
               (calendar, panel, names, industries, bench), mult=args.target_mult)


if __name__ == "__main__":
    raise SystemExit(main())
