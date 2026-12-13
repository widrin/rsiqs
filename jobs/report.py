"""绩效报告：把数据库里的账户净值渲染成 quantstats tearsheet（离线，只读 nav 表，不碰回测引擎）。

每天净值都在 sqlite 里，但只有企业微信的几行文字，看不出收益来自哪个月、回撤是什么形态。
这里用 quantstats 生成月度热力、回撤区间、滚动夏普、Sortino/Calmar 等完整的 HTML 报告，
指标口径仍以 engine.metrics 为准（和评估器、日报完全一致）。

用法：
  uv run python -m jobs.report                      # 全部账户，输出到 reports/
  uv run python -m jobs.report --account h:active   # 只出指定账户（可重复）
  uv run python -m jobs.report --out reports/2026-12
"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

import pandas as pd

from config import get_settings
from engine import metrics
from engine.store import Store
from notify.format import account_label

log = logging.getLogger("rsiqs.jobs.report")

BENCH_ACCOUNT = "bench:csi300"
BENCH_TITLE = "CSI300"
MIN_RET_DAYS = 20  # 少于这么多收益日，tearsheet 的月度/滚动区块全是空表，不出更省事
DEFAULT_OUT = Path("reports")

_SUMMARY_COLS = ["名称", "总收益", "年化", "夏普", "最大回撤", "年化超额", "收益天数"]


def resolve_db(settings) -> Path:
    db = Path(settings.db_path)
    return db if db.is_absolute() else settings.root / db


def open_store(db: Path) -> Store:
    return Store(db)


def report_accounts(store: Store) -> list[str]:
    """所有非基准账户，基准只作为对比基准。"""
    return [a for a in store.list_accounts() if a != BENCH_ACCOUNT]


def summary_table(store: Store) -> pd.DataFrame:
    """每账户一行：总收益、年化、夏普、最大回撤、年化超额、收益天数。

    指标与 engine.metrics.summarize 同口径（夏普按 252 日年化，超额为日超额均值 × 252）。
    收益日不足 MIN_RET_DAYS 的账户只给总收益和回撤：几天的样本年化出来是 −99.8% 这种噪音。
    基准没有数据时年化超额留空，不用策略自己跟自己比。
    """
    bench = store.nav_series(BENCH_ACCOUNT)
    bench_r = metrics.daily_returns(bench)
    rows: dict[str, dict] = {}
    for acc in report_accounts(store):
        nav = store.nav_series(acc)
        if nav.empty:
            continue
        r = metrics.daily_returns(nav)
        enough = len(r) >= MIN_RET_DAYS
        ex = metrics.excess_returns(r, bench_r) if not bench_r.empty else pd.Series(dtype=float)
        rows[acc] = {
            "名称": account_label(acc),
            "总收益": float(nav.iloc[-1] / nav.iloc[0] - 1.0),
            "年化": metrics.annualized_return(r) if enough else float("nan"),
            "夏普": metrics.sharpe(r) if enough else float("nan"),
            "最大回撤": metrics.max_drawdown(nav),
            "年化超额": float(ex.mean() * 252) if (enough and len(ex)) else float("nan"),
            "收益天数": int(len(r)),
        }
    if not rows:
        return pd.DataFrame(columns=_SUMMARY_COLS)
    df = pd.DataFrame.from_dict(rows, orient="index")[_SUMMARY_COLS]
    df.index.name = "账户"
    return df


def tearsheet_path(out_dir: Path, account: str) -> Path:
    return out_dir / f"tearsheet_{account.replace(':', '_')}.html"


def chart_label(account: str) -> str:
    """图表用的短标签：去掉括号里的账户键，并把冒号换成间隔符。

    altair（st.line_chart 的底层）把列名当 field 简写解析，名字里带冒号会被当成编码类型分隔符而报错。
    """
    return account_label(account).split("（")[0].replace(":", "·")


def write_tearsheet(account: str, nav: pd.Series, bench_nav: pd.Series, out_dir: Path) -> Path | None:
    """生成单个账户的 tearsheet；收益日不足时返回 None（不写空报告）。

    标题传账户键名而不是中文显示名：quantstats 的绘图函数把字体写死为 Arial，
    中文标题会渲染成方框。报告正文本来就是英文界面，键名不会造成歧义。
    """
    r = metrics.daily_returns(nav)
    if len(r) < MIN_RET_DAYS:
        log.warning("%s 只有 %d 个收益日，跳过报告（至少需要 %d）", account, len(r), MIN_RET_DAYS)
        return None
    bench_r = None
    if not bench_nav.empty:
        bench_r = metrics.daily_returns(bench_nav)
        r, bench_r = r.align(bench_r, join="inner")  # 基准缺当日数据时按交集比，避免整段是 NaN
        if len(r) < MIN_RET_DAYS:
            log.warning("%s 与基准重叠只有 %d 个收益日，跳过报告", account, len(r))
            return None
    import matplotlib

    matplotlib.use("Agg")  # 只写文件，不弹窗：避免 tkinter 后端在无头环境（计划任务/测试）里报错
    import quantstats as qs  # 延迟导入：不生成报告时不必加载 matplotlib

    out = tearsheet_path(out_dir, account)
    out_dir.mkdir(parents=True, exist_ok=True)
    qs.reports.html(r, benchmark=bench_r, title=account, benchmark_title=BENCH_TITLE,
                    output=str(out), periods_per_year=252, figfmt="svg")
    return out


def build_reports(store: Store, out_dir: Path, accounts: list[str] | None = None) -> list[Path]:
    """为指定账户（默认全部）生成 tearsheet，返回实际写出的文件。"""
    bench = store.nav_series(BENCH_ACCOUNT)
    made: list[Path] = []
    for acc in accounts or report_accounts(store):
        nav = store.nav_series(acc)
        if nav.empty:
            log.warning("%s 没有净值记录，跳过", acc)
            continue
        path = write_tearsheet(acc, nav, bench, out_dir)
        if path is not None:
            made.append(path)
    return made


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成 quantstats 绩效报告（离线，只读 sqlite）")
    ap.add_argument("--account", action="append", help="只出指定账户，可重复；默认全部")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help=f"输出目录，默认 {DEFAULT_OUT}")
    args = ap.parse_args(argv)
    pd.set_option("display.unicode.east_asian_width", True)  # 中文列名对齐

    settings = get_settings()
    store = open_store(resolve_db(settings))
    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = settings.root / out_dir

    made = build_reports(store, out_dir, args.account)
    table = summary_table(store)
    if not table.empty:
        print(table.to_string(float_format=lambda x: f"{x:,.4f}"))
        if table["年化"].isna().any():
            print(f"注：收益日不足 {MIN_RET_DAYS} 的账户不计算年化/夏普/超额（样本太短的数值没有意义）")
    for path in made:
        print(f"报告已写入 {path}")
    if not made:
        log.warning("没有生成任何报告（账户无净值或收益日不足 %d）", MIN_RET_DAYS)
    return 0 if made else 1


if __name__ == "__main__":
    raise SystemExit(main())
