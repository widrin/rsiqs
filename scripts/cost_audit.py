# scripts/cost_audit.py
"""成本与换手审计：统计回测成交额、佣金税费、滑点假设下的隐性成本，回答
"净收益里有多少被交易成本吃掉"。（只读，需本地缓存；不在 pytest 中运行）

    uv run python scripts/cost_audit.py                      # 默认研究现任策略
    uv run python scripts/cost_audit.py --strategy ind_rs_adaptive3c_2611

口径：
- 双边成交额/净值 = (买入成交额 + 卖出成交额) / 当年平均净值；单边换手约为它的一半。
- 佣金税费直接取 Fill.fee（engine.rules 按日期分段：佣金万 2.5 起 5 元、印花税卖出、过户费万 0.1）。
- 滑点成本按 broker 的 10bps 单边假设折算为 成交额 × 0.1%：买价抬高、卖价压低的实际损耗，属估算。
- "毛年化 ≈ 净年化 + 年均成本"是算术近似，只用来判断成本量级，不是精确重算。
- 只算 train / val；留出期数值按项目约定不外传。
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd  # noqa: E402

from engine.backtest import run_backtest  # noqa: E402
from engine.evaluator import SPLITS  # noqa: E402
from engine.metrics import summarize  # noqa: E402
from scripts.gate_overlay import SEGMENTS, _setup, default_strategy  # noqa: E402
from strategies.base import load_strategy  # noqa: E402

SLIP_BPS = 10.0  # 与 engine.broker.SimBroker 的默认滑点一致


def by_year(fills, nav: pd.Series) -> list[dict]:
    """按成交年份汇总笔数、双边成交额、佣金税费、滑点估算，并折算成占当年平均净值的比例。"""
    avg = nav.groupby(nav.index.year).mean()
    acc: dict[int, dict] = {}
    for f in fills:
        r = acc.setdefault(f.date.year, {"buy": 0, "sell": 0, "notional": 0.0, "fee": 0.0})
        r["notional"] += f.qty * f.price
        r["fee"] += f.fee
        r["buy" if f.side == "BUY" else "sell"] += 1
    rows = []
    for year in sorted(acc):
        r, base = acc[year], float(avg.get(year, 0.0)) or 1.0
        slip = r["notional"] * SLIP_BPS / 10_000
        rows.append({"year": year, "buy": r["buy"], "sell": r["sell"],
                     "turnover": r["notional"] / base, "fee": r["fee"] / base,
                     "slip": slip / base, "total": (r["fee"] + slip) / base})
    return rows


def by_reason(fills) -> list[dict]:
    """按卖出原因（到期/止损/止盈）汇总笔数、成交额与成本；买入单合并为"买入"一组。
    成本 = 佣金税费 + 成交额 × 滑点假设，用来回答换手成本究竟花在哪类卖出上。"""
    acc: dict[str, dict] = {}
    for f in fills:
        key = f.reason if f.side == "SELL" else "买入"
        r = acc.setdefault(key, {"side": f.side, "count": 0, "notional": 0.0, "fee": 0.0})
        r["count"] += 1
        r["notional"] += f.qty * f.price
        r["fee"] += f.fee
    total = sum(r["notional"] for r in acc.values()) or 1.0
    rows = [{"reason": k, **r, "share": r["notional"] / total,
             "cost": r["fee"] + r["notional"] * SLIP_BPS / 10_000} for k, r in acc.items()]
    return sorted(rows, key=lambda r: -r["notional"])


def summary(rows: list[dict], ann_return: float) -> dict:
    """年均成本按各年成本的算术均值（含不完整年份，量级判断足够）。"""
    cost = sum(r["total"] for r in rows) / len(rows) if rows else 0.0
    return {"cost": cost, "gross": ann_return + cost,
            "share": cost / ann_return if ann_return > 0 else float("nan")}


def audit(name: str, deps, out=sys.stdout) -> int:
    calendar, panel, names, industries, bench = deps
    strategy = load_strategy(name)
    for key in SEGMENTS:
        start, end = SPLITS[key]
        end = end or calendar.last()
        res = run_backtest(strategy, panel, names, calendar, start, end, bench, industries=industries)
        rows = by_year(res.fills, res.nav)
        m = summarize(res.nav, bench.loc[res.nav.index])
        s = summary(rows, m["ann_return"])
        print(f"\n[{key}] {start} ~ {end}　净年化 {m['ann_return']:.2%}　年化超额 {m['excess_ann']:.2%}", file=out)
        print(f"{'年':<6}{'买/卖笔数':>12}{'双边成交额/净值':>16}{'佣金税费':>10}{'滑点(估)':>10}{'成本合计':>10}", file=out)
        for r in rows:
            print(f"{r['year']:<6}{r['buy']:>5}/{r['sell']:<5}{r['turnover']:>13.1f}x"
                  f"{r['fee']:>10.2%}{r['slip']:>10.2%}{r['total']:>10.2%}", file=out)
        print(f"年均成本 {s['cost']:.2%}（含滑点估算）　毛年化 ≈ {s['gross']:.2%}"
              f"　成本占净收益 {s['share']:.0%}", file=out)
        reasons = by_reason(res.fills)
        total_cost = sum(r["cost"] for r in reasons) or 1.0
        print(f"\n{'卖出原因':<6}{'笔数':>8}{'成交额占比':>12}{'成本占比':>10}", file=out)
        for r in reasons:
            print(f"{r['reason']:<6}{r['count']:>8}{r['share']:>12.1%}{r['cost'] / total_cost:>10.1%}", file=out)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="成本与换手审计（只读）")
    ap.add_argument("--strategy", help="策略名；缺省用库里现任")
    args = ap.parse_args(argv)
    store, calendar, panel, names, industries, bench = _setup()
    return audit(args.strategy or default_strategy(store), (calendar, panel, names, industries, bench))


if __name__ == "__main__":
    raise SystemExit(main())
