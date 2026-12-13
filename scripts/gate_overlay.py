# scripts/gate_overlay.py
"""市场闸 overlay 离线研究：把连续的仓位上限系数叠加到策略已实现日收益上，
对比"不设闸"与"设闸"在训练段/验证段的回撤与超额收益。（需本地缓存，不在 pytest 中运行）

    uv run python scripts/gate_overlay.py                       # 默认研究现任策略
    uv run python scripts/gate_overlay.py --strategy ind_rs_adaptive3c_2611

口径（只读，不改 engine、不改策略、不写库）：
- 仓位系数 k 只看前一日收盘可知的市场状态：广度 = 股票池里收盘站上 MA20 的占比。
  k = clip((广度 - K_ZERO) / (K_FULL - K_ZERO), 0, 1)：广度 >= 50% 满仓、<= 15% 空仓、中间线性。
  用渐变而不是硬闸，是因为硬闸（广度 > 50% 且中位 r20 > 0）虽然能把训练段回撤压到 -21%~-35%，
  但会在验证段踏空、超额转负。
- r_t' = r_t × k_{t-1}：t 日收益来自 t-1 收盘持有的仓位，用 t-1 的信号缩放不产生未来函数。
- 忽略调仓成本与现金收益：这是筛选工具，不是重新回测。它只回答"压回撤与保超额能不能兼得"。
- 只算 train / val 两段。留出期数值按项目约定不外传，这里也不打印。
"""
import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd  # noqa: E402

from config import get_settings  # noqa: E402
from data.cache import BarCache  # noqa: E402
from engine.backtest import run_backtest  # noqa: E402
from engine.calendar import TradingCalendar  # noqa: E402
from engine.evaluator import GATE, SPLITS  # noqa: E402
from engine.metrics import summarize  # noqa: E402
from engine.store import Store  # noqa: E402
from strategies.base import load_strategy  # noqa: E402

BENCHMARK = "sh000300"
HISTORY_START = date(2015, 6, 1)  # 与 engine.run_eval 一致：评分窗口从同一起点取数
MA_WINDOW = 20
K_ZERO = 0.15   # 广度 <= 15% 视为全面转弱，空仓
K_FULL = 0.50   # 广度 >= 50% 视为市场健康，满仓
SEGMENTS = ("train", "val")


def breadth(panel: dict[str, pd.DataFrame], window: int = MA_WINDOW) -> pd.Series:
    """股票池每日"收盘站上 MA{window}"的占比。停牌日不参与分母（没有当日收盘）。"""
    closes = pd.concat({code: df["close"] for code, df in panel.items()}, axis=1)
    ma = closes.rolling(window).mean()
    above = (closes > ma).astype(float).where(closes.notna() & ma.notna())
    return above.mean(axis=1)


def position_factor(breadth_series: pd.Series) -> pd.Series:
    """广度 → 仓位系数，线性渐变并夹到 [0, 1]。广度缺失（历史开头 MA 还没成形）按满仓处理。"""
    return ((breadth_series - K_ZERO) / (K_FULL - K_ZERO)).clip(0.0, 1.0).fillna(1.0)


def apply_overlay(nav: pd.Series, k: pd.Series) -> pd.Series:
    """t 日收益乘以 t-1 的仓位系数；第一个收益日没有前一日信号，按满仓。返回同起点的净值。"""
    r = nav.astype(float).pct_change().fillna(0.0)
    lag = k.reindex(r.index).shift(1).fillna(1.0).clip(0.0, 1.0)
    return nav.iloc[0] * (1.0 + r * lag).cumprod()


def _setup():
    settings = get_settings()
    db = Path(settings.root) / settings.db_path
    store = Store(db)
    cache = BarCache(db, client=None)
    bench = cache.load_index(BENCHMARK)
    if bench.empty:
        raise SystemExit(f"缓存里没有基准指数 {BENCHMARK}：先运行 python -m jobs.bootstrap")
    calendar = TradingCalendar(ts.date() for ts in bench.index)
    panel, names, industries = cache.load_panel(cache.codes(), HISTORY_START, calendar.last())
    return store, calendar, panel, names, industries, bench / bench.iloc[0]


def default_strategy(store: Store) -> str:
    incumbents = store.strategies_with_status("incumbent")
    if not incumbents:
        raise SystemExit("库里没有现任策略，请用 --strategy 指定")
    return incumbents[0]


HEADER = f"{'口径':<8}{'总收益':>10}{'年化':>9}{'夏普':>8}{'最大回撤':>10}{'年化超额':>10}{'平均仓位':>10}{'空仓占比':>10}"


def _row(label: str, m: dict, k: pd.Series) -> str:
    return (f"{label:<8}{m['total_return']:>10.2%}{m['ann_return']:>9.2%}{m['sharpe']:>8.2f}"
            f"{m['max_dd']:>10.2%}{m['excess_ann']:>10.2%}{k.mean():>10.2f}{(k <= 0.0).mean():>10.1%}")


def run(name: str, deps, out=sys.stdout) -> int:
    """deps = (calendar, panel, names, industries, bench)，与 _setup 的返回对应（store 用不到）。"""
    calendar, panel, names, industries, bench = deps
    strategy = load_strategy(name)
    br = breadth(panel)
    k_all = position_factor(br)
    # 诊断只用 train+val 区间：留出期的市场状态同样不外传
    seen = k_all.loc[pd.Timestamp(SPLITS["train"][0]):pd.Timestamp(SPLITS["val"][1] or calendar.last())]
    print(f"策略 {name}：train+val 广度 10/50/90% = {br.loc[seen.index].quantile(0.1):.0%}/"
          f"{br.loc[seen.index].quantile(0.5):.0%}/{br.loc[seen.index].quantile(0.9):.0%}，"
          f"仓位系数 {seen.quantile(0.1):.2f}/{seen.quantile(0.5):.2f}/{seen.quantile(0.9):.2f}", file=out)
    for key in SEGMENTS:
        start, end = SPLITS[key]
        end = end or calendar.last()
        res = run_backtest(strategy, panel, names, calendar, start, end, bench, industries=industries)
        over = apply_overlay(res.nav, k_all)
        k = k_all.reindex(over.index).fillna(1.0)
        base_m = summarize(res.nav, bench.loc[res.nav.index])
        over_m = summarize(over, bench.loc[over.index])
        print(f"\n[{key}] {start} ~ {end}", file=out)
        print(HEADER, file=out)
        print(_row("无闸", base_m, k), file=out)
        print(_row("线性闸", over_m, k), file=out)
        dd_ok = over_m["max_dd"] >= GATE["train_max_dd" if key == "train" else "val_max_dd"]
        extra = "" if key == "train" else (
            f" 超额门槛({'过' if over_m['excess_ann'] >= GATE['val_excess_ann'] else '不过'})")
        print(f"设闸后 回撤门槛({'过' if dd_ok else '不过'}){extra}", file=out)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="市场闸 overlay 离线研究（只读）")
    ap.add_argument("--strategy", help="策略名；缺省用库里现任")
    args = ap.parse_args(argv)
    store, calendar, panel, names, industries, bench = _setup()
    return run(args.strategy or default_strategy(store), (calendar, panel, names, industries, bench))


if __name__ == "__main__":
    raise SystemExit(main())
