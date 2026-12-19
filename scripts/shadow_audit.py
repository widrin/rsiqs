"""影子盘前向表现审计（只读）。"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import get_settings  # noqa: E402
from engine.metrics import summarize  # noqa: E402
from engine.store import Store  # noqa: E402
from jobs.common import ACTIVE_ACCOUNT, BENCH_ACCOUNT  # noqa: E402

DEFAULT_ACCOUNT = "h:candidate"
MIN_RECOMMENDATION_DAYS = 20
MIN_RETURN_DAYS = 20


def _date(value: str | date | None) -> date | None:
    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(value)


def _within(index: pd.DatetimeIndex, start: date | None, end: date | None) -> pd.DatetimeIndex:
    mask = (index >= pd.Timestamp(start)) if start else pd.Series(True, index=index).to_numpy()
    if end:
        mask &= index <= pd.Timestamp(end)
    return index[mask]


def _metrics(store: Store, account: str, benchmark: str,
             start: date | None, end: date | None) -> tuple[dict, pd.Series]:
    nav = store.nav_series(account)
    nav = nav.loc[_within(nav.index, start, end)]
    bench = store.nav_series(benchmark)
    common = nav.index.intersection(bench.index)
    result = summarize(nav.loc[common], bench.loc[common]) if len(common) else summarize(nav, pd.Series(dtype=float))
    result["nav_points"] = int(len(nav))
    result["mean_nav"] = float(nav.mean()) if len(nav) else 0.0
    return result, nav


def _recommendations(store: Store, account: str,
                     start: date | None, end: date | None) -> dict:
    rows = store.conn.execute(
        "SELECT d, picks FROM recommendations WHERE account=? ORDER BY d", (account,)).fetchall()
    days = []
    non_empty = []
    pick_count = 0
    for raw_day, raw_picks in rows:
        d = date.fromisoformat(raw_day)
        if (start and d < start) or (end and d > end):
            continue
        picks = json.loads(raw_picks)
        days.append(d)
        if picks:
            non_empty.append(d)
            pick_count += len(picks)
    return {
        "recommendation_days": len(days),
        "effective_recommendation_days": len(non_empty),
        "pick_count": pick_count,
        "first_recommendation": days[0].isoformat() if days else None,
        "last_recommendation": days[-1].isoformat() if days else None,
    }


def _trades(store: Store, account: str, start: date | None, end: date | None,
            mean_nav: float) -> dict:
    acc = store.load_account(account)
    fills = [] if acc is None else [f for f in acc.trades
                                    if (not start or f.date >= start) and (not end or f.date <= end)]
    notional = sum(float(f.qty) * float(f.price) for f in fills)
    return {
        "trade_count": len(fills),
        "buy_count": sum(f.side == "BUY" for f in fills),
        "sell_count": sum(f.side == "SELL" for f in fills),
        "turnover": notional / mean_nav if mean_nav > 0 else 0.0,
    }


def audit(store: Store, account: str = DEFAULT_ACCOUNT,
          benchmark: str = BENCH_ACCOUNT, start: date | str | None = None,
          end: date | str | None = None,
          min_recommendation_days: int = MIN_RECOMMENDATION_DAYS,
          min_return_days: int = MIN_RETURN_DAYS) -> dict:
    """汇总影子盘实际样本与前向表现，不写入数据库。"""
    start, end = _date(start), _date(end)
    metrics, nav = _metrics(store, account, benchmark, start, end)
    recs = _recommendations(store, account, start, end)
    result = {
        "account": account,
        "benchmark": benchmark,
        "start": start.isoformat() if start else (nav.index[0].date().isoformat() if len(nav) else None),
        "end": end.isoformat() if end else (nav.index[-1].date().isoformat() if len(nav) else None),
        "recommendations": recs,
        "metrics": metrics,
        "active_metrics": None if account == ACTIVE_ACCOUNT else _metrics(
            store, ACTIVE_ACCOUNT, benchmark, start, end)[0],
        "trades": _trades(store, account, start, end, metrics["mean_nav"]),
        "min_recommendation_days": min_recommendation_days,
        "min_return_days": min_return_days,
    }
    effective_days = recs["effective_recommendation_days"]
    return_days = metrics["n_days"]
    warnings = []
    if effective_days < min_recommendation_days:
        warnings.append(f"有效推荐日仅 {effective_days} 天，低于观察门槛 {min_recommendation_days} 天")
    if return_days < min_return_days:
        warnings.append(f"净值收益日仅 {return_days} 天，低于观察门槛 {min_return_days} 天")
    result["sample_sufficient"] = not warnings
    result["warnings"] = warnings
    return result


def _open_store() -> Store:
    settings = get_settings()
    db_path = Path(settings.db_path)
    if not db_path.is_absolute():
        db_path = settings.root / db_path
    return Store(db_path)


def _print_report(report: dict) -> None:
    metrics = report["metrics"]
    recs = report["recommendations"]
    trades = report["trades"]
    print(f"影子盘审计：{report['account']}  窗口 {report['start'] or '-'} ~ {report['end'] or '-'}")
    print(f"有效推荐日 {recs['effective_recommendation_days']}/{recs['recommendation_days']}，推荐标的 {recs['pick_count']} 个")
    print(f"净值收益日 {metrics['n_days']}，总收益 {metrics['total_return']:+.2%}，年化 {metrics['ann_return']:+.2%}，"
          f"超额年化 {metrics['excess_ann']:+.2%}，Sharpe {metrics['sharpe']:.2f}，最大回撤 {metrics['max_dd']:.2%}")
    if report["active_metrics"]:
        active = report["active_metrics"]
        print(f"主策略对照：总收益 {active['total_return']:+.2%}，年化 {active['ann_return']:+.2%}，"
              f"超额年化 {active['excess_ann']:+.2%}，最大回撤 {active['max_dd']:.2%}")
    print(f"交易 {trades['trade_count']} 笔（买 {trades['buy_count']} / 卖 {trades['sell_count']}），换手 {trades['turnover']:.2%}")
    print(f"样本充足：{'是' if report['sample_sufficient'] else '否'}")
    for warning in report["warnings"]:
        print(f"提示：{warning}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="影子盘前向表现审计（只读）")
    parser.add_argument("--account", default=DEFAULT_ACCOUNT)
    parser.add_argument("--benchmark", default=BENCH_ACCOUNT)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--min-days", type=int, default=MIN_RECOMMENDATION_DAYS)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    report = audit(_open_store(), account=args.account, benchmark=args.benchmark,
                   start=args.start, end=args.end, min_recommendation_days=args.min_days,
                   min_return_days=args.min_days)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.as_json else "")
    if not args.as_json:
        _print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
