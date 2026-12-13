# scripts/crosscheck_bars.py
"""手工交叉校验：把缓存里的日线涨跌幅与 adata 这个独立数据源逐日比对。（需联网，不在 pytest 中运行）

    uv add --dev adata
    uv run python scripts/crosscheck_bars.py --codes 5 --days 180

只读：不写缓存、不落文件，结果打印到 stdout。adata 是可选依赖（只用于核对数据，不进生产依赖）。
比的是收盘价算出的日涨跌幅而不是价格本身：前复权整体平移不影响涨跌幅，除权日两边出现差异是正常的
（缓存是前复权价，adata 的复权口径未必相同），但持续偏离就说明有一边的数据不可信。
"""
import argparse
import random
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd  # noqa: E402

from config import get_settings  # noqa: E402
from data.cache import BarCache  # noqa: E402

TOL = 0.005  # 日涨跌幅相差超过 0.5 个百分点即视为偏离
SHOW = 5     # 每只股票最多列出的偏离天数


def compare(ours: pd.Series, theirs: pd.Series, tol: float = TOL) -> tuple[int, pd.DataFrame]:
    """逐日比对两个日涨跌幅序列（日期索引），返回 (共同交易日数, |差| > tol 的行)。

    返回的表有 ours / theirs / diff 三列；任一边缺数据的日子不参与比对。"""
    both = pd.concat({"ours": ours, "theirs": theirs}, axis=1).dropna()
    diff = both["ours"] - both["theirs"]
    return len(both), both[diff.abs() > tol].assign(diff=diff[diff.abs() > tol])


def _returns(df) -> pd.Series:
    """adata 的日线 → 日涨跌幅（日期索引）。用收盘价自己算，避免猜它的涨跌幅列名和单位。"""
    if df is None or len(df) == 0:
        return pd.Series(dtype=float)
    cols = {str(c).lower(): c for c in df.columns}
    date_col = next((cols[k] for k in ("trade_date", "date") if k in cols), None)
    if date_col is None or "close" not in cols:
        raise ValueError(f"adata 返回缺少日期或收盘价列，实际列 {list(df.columns)}")
    idx = pd.DatetimeIndex(pd.to_datetime(df[date_col])).normalize()
    close = pd.Series(pd.to_numeric(df[cols["close"]], errors="coerce").to_numpy(dtype=float), index=idx)
    return close.sort_index().pct_change()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="缓存日线 vs adata 交叉校验（只读）")
    ap.add_argument("--codes", type=int, default=5, help="随机抽样的股票数")
    ap.add_argument("--days", type=int, default=180, help="回看的自然日数")
    ap.add_argument("--tol", type=float, default=TOL, help="日涨跌幅差的容忍度")
    args = ap.parse_args(argv)
    try:
        import adata
    except ImportError:
        print("未安装 adata：uv add --dev adata 后重试（只用于研究核对的独立源，不进入生产依赖）")
        return 2

    settings = get_settings()
    cache = BarCache(Path(settings.root) / settings.db_path, client=None)
    codes = cache.codes()
    if not codes:
        print("缓存里没有日线：先运行 python -m jobs.bootstrap")
        return 1
    picked = random.Random(0).sample(codes, min(args.codes, len(codes)))
    end = date.today()
    start = end - timedelta(days=args.days)
    compared = bad_total = 0
    for code in picked:
        try:
            df = adata.stock.market.get_market(stock_code=code, start_date=start.isoformat(),
                                               end_date=end.isoformat(), k_type=1, adjust_type=1)
            theirs = _returns(df)
        except Exception as e:  # noqa: BLE001 - 单只取数失败不影响其他样本
            print(f"{code}: adata 取数失败 {type(e).__name__}: {e}")
            continue
        panel = cache.load_panel([code], start, end)[0]
        if code not in panel:
            print(f"{code}: 缓存里没有这段区间的数据")
            continue
        n, bad = compare(panel[code]["close"].pct_change(), theirs, args.tol)
        compared += n
        bad_total += len(bad)
        print(f"{code}: 比对 {n} 天，偏离 {len(bad)} 天")
        for ts, row in bad.head(SHOW).iterrows():
            print(f"  {ts.date()}  缓存 {row['ours']:+.4f}  adata {row['theirs']:+.4f}  差 {row['diff']:+.4f}")
    print(f"合计：抽样 {len(picked)} 只、比对 {compared} 个股票日，偏离 {bad_total} 个（容忍度 {args.tol:.2%}）")
    return 1 if bad_total else 0


if __name__ == "__main__":
    raise SystemExit(main())
