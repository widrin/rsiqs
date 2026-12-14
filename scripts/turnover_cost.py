# scripts/turnover_cost.py
"""换手成本的精细化量化：单笔往返成本、金额加权单笔盈亏、滑点假设敏感性，
以及"把年成本压到目标值需要多少笔"——为下一步降换手提供明确靶子。（只读，需本地缓存）

    uv run python scripts/turnover_cost.py                  # 默认研究现任策略
    uv run python scripts/turnover_cost.py --target-cost 3 # 目标年成本 3%

口径：
- 单笔往返成本 =（买卖两笔的佣金税费 + 双边滑点）/ 买入成交额；滑点按 bps 假设线性折算。
- 金额加权单笔盈亏 = Σ(单笔收益率 × 买入金额) / Σ买入金额，比等权口径更接近组合实际。
- 扣成本净期望 = 加权盈亏 − 单笔往返成本（算术近似，未考虑复利与仓位变化）。
- 滑点敏感性只改成本假设、不重跑策略决策（策略行为对 5bps 差异不敏感，属可接受的近似）。
- 只算 train / val；留出期数值按项目约定不外传。
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.backtest import run_backtest  # noqa: E402
from engine.evaluator import SPLITS  # noqa: E402
from engine.metrics import summarize  # noqa: E402
from scripts.cost_audit import by_year  # noqa: E402
from scripts.gate_overlay import SEGMENTS, _setup, default_strategy  # noqa: E402
from scripts.stop_loss_diag import pair_fills  # noqa: E402
from strategies.base import load_strategy  # noqa: E402

SLIP_BPS = 10.0
BPS_GRID = (5.0, 10.0, 15.0, 20.0)


def per_trade(pairs, slip_bps: float = SLIP_BPS) -> dict:
    """金额加权的单笔往返成本、单笔盈亏与扣成本净期望。"""
    buy_notional = sum(b.qty * b.price for b, _ in pairs)
    if not pairs or buy_notional <= 0:
        return {"n": 0, "notional": 0.0, "cost": float("nan"),
                "pnl": float("nan"), "net": float("nan")}
    fee = sum(b.fee + s.fee for b, s in pairs)
    slip = 2 * buy_notional * slip_bps / 10_000  # 买卖各一次，用买入金额近似
    pnl = sum((s.price / b.price - 1) * b.qty * b.price for b, s in pairs)
    cost = (fee + slip) / buy_notional
    weighted = pnl / buy_notional
    return {"n": len(pairs), "notional": buy_notional, "cost": cost,
            "pnl": weighted, "net": weighted - cost}


def sensitivity(rows: list[dict], ann_return: float, bps_list=BPS_GRID,
                base_bps: float = SLIP_BPS) -> list[dict]:
    """不同滑点假设下的年均成本，以及相对 10bps 基准回测调整后的净年化。
    回测净值已含 10bps 滑点，所以真实净年化 = 回测净年化 +（基准成本 − 该假设成本）。"""
    def cost_at(bps: float) -> float:
        return (sum(r["fee"] + r["turnover"] * bps / 10_000 for r in rows) / len(rows)
                if rows else 0.0)

    base = cost_at(base_bps)
    out = []
    for bps in bps_list:
        cost = cost_at(bps)
        out.append({"bps": bps, "cost": cost, "net": ann_return + (base - cost)})
    return out


def probe(name: str, deps, target_cost: float = 0.03, out=sys.stdout) -> int:
    calendar, panel, names, industries, bench = deps
    strategy = load_strategy(name)
    for key in SEGMENTS:
        start, end = SPLITS[key]
        end = end or calendar.last()
        res = run_backtest(strategy, panel, names, calendar, start, end, bench, industries=industries)
        rows = by_year(res.fills, res.nav)
        m = summarize(res.nav, bench.loc[res.nav.index])
        pairs = pair_fills(res.fills)
        pt = per_trade(pairs)
        years = max((res.nav.index[-1] - res.nav.index[0]).days / 365.25, 1e-9)
        trades_per_year = pt["n"] / years
        turnover = sum(r["turnover"] for r in rows) / len(rows) if rows else 0.0
        print(f"\n[{key}] {start} ~ {end}　往返 {pt['n']} 笔（{trades_per_year:.0f} 笔/年）"
              f"　双边成交额 {turnover:.1f}x/年", file=out)
        print(f"单笔往返成本 {pt['cost']:.2%}　金额加权单笔盈亏 {pt['pnl']:+.2%}"
              f"　扣成本净 {pt['net']:+.2%}", file=out)
        print(f"\n{'滑点假设':<10}{'年均成本':>10}{'净年化(相对10bps)':>18}", file=out)
        for s in sensitivity(rows, m["ann_return"]):
            label = f"{s['bps']:.0f}bps"
            print(f"{label:<10}{s['cost']:>10.2%}{s['net']:>18.2%}", file=out)
        # 压到目标成本需要的年笔数：单笔成本占净值 = 单笔金额占比 × 单笔往返成本
        amount_ratio = pt["notional"] / pt["n"] / float(res.nav.mean())
        need = target_cost / (amount_ratio * pt["cost"]) if amount_ratio * pt["cost"] > 0 else 0.0
        print(f"\n把年均成本压到 {target_cost:.0%} 需要年笔数 ≤ {need:.0f}（现 {trades_per_year:.0f} 笔），"
              f"约需减掉 {max(1 - need / trades_per_year, 0):.0%} 的交易", file=out)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="换手成本精细化量化（只读）")
    ap.add_argument("--strategy", help="策略名；缺省用库里现任")
    ap.add_argument("--target-cost", type=float, default=0.03, help="目标年成本，默认 0.03")
    args = ap.parse_args(argv)
    store, calendar, panel, names, industries, bench = _setup()
    return probe(args.strategy or default_strategy(store),
                 (calendar, panel, names, industries, bench), args.target_cost)


if __name__ == "__main__":
    raise SystemExit(main())
