"""假设：现任 ind_rs_adaptive3c_2611 选股信号本身可用，但 train 上存在一类「行业相对强、个股仍处中期下跌」的伪信号——r20 好看只是超跌反弹，5 日后易被止损。加一道最朴素的趋势过滤（个股 r60>0 且 close>60 日均线）应剔除这类反弹陷阱股，从而在保持 val 超额的同时抬高 train 夏普。

经济学理由：A 股 T+1+开盘成交结构下，中期下降通道中的日内反弹往往是散户接盘、次日开盘易跳空低走直接触发止损；中期趋势向上的股票被止损后也更容易拿回。趋势过滤省成本、省止损次数。

与现任差异：仅增加一条 r60>0 且 close>ma60 的硬过滤，其余（行业 top5、rank(r20)-rank(r5)、每日 1 只、0.30/0.22 双档刹车、1.5σ/3σ/5 日）完全保持，可直接比较。

失效环境：市场进入普涨的 V 型反转初期，趋势过滤会踏空超跌反弹最强的标的，此时超额落后。"""
import math

import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class IndRsTrendFilter:
    name = "ind_rs_trendfilter_2612"
    min_rows = 60
    slow_rows = 250
    min_amount = 1e8
    daily_picks = 1
    dd_stop = 0.30
    dd_slow = 0.22

    def select(self, view: DataView) -> list[Pick]:
        rows = []
        dds = []
        for code in view.codes():
            name = view.name(code)
            if is_st(name):
                continue
            hs = view.history(code, self.slow_rows)
            if len(hs) < self.min_rows or hs.index[-1].date() != view.asof:
                continue
            if not hs["amount"].iloc[-20:].mean() >= self.min_amount:
                continue
            h = hs.iloc[-self.min_rows:]
            last = h.iloc[-1]
            close, prev = float(last["close"]), float(last["prev_close"])
            if not (math.isfinite(close) and math.isfinite(prev) and close > 0 and prev > 0):
                continue
            up, _ = limit_prices(code, name, prev, view.asof)
            if at_limit_up(close, up):
                continue
            c = h["close"]
            r20 = float(c.iloc[-1] / c.iloc[-21] - 1)
            r5 = float(c.iloc[-1] / c.iloc[-6] - 1)
            r60 = float(c.iloc[-1] / c.iloc[0] - 1)
            ma60 = float(c.mean())
            daily_ret = c.pct_change().dropna()
            sigma20 = float(daily_ret.iloc[-20:].std())
            if not (math.isfinite(r20) and math.isfinite(r5) and math.isfinite(r60)
                    and math.isfinite(ma60) and math.isfinite(sigma20)
                    and ma60 > 0 and sigma20 > 0):
                continue
            peak = float(hs["close"].max())
            if math.isfinite(peak) and peak > 0:
                dds.append(max(0.0, 1.0 - close / peak))
            industry = view.industry(code) or "未知"
            rows.append({"code": code, "name": name, "industry": industry, "close": close,
                         "r20": r20, "r5": r5, "r60": r60, "ma60": ma60, "sigma20": sigma20})
        if len(rows) < 50 or len(dds) < 50:
            return []

        df = pd.DataFrame(rows)
        dd_med = float(pd.Series(dds).median())
        if not math.isfinite(dd_med):
            return []
        if dd_med >= self.dd_stop:
            return []
        if dd_med >= self.dd_slow and view.asof.toordinal() % 2 == 1:
            return []

        # 趋势过滤：中期为正且站上 60 日均线
        df = df[(df["r60"] > 0) & (df["close"] > df["ma60"])].copy()
        if len(df) < 30:
            return []

        ind = df.groupby("industry", as_index=False).agg(
            ind_r20=("r20", "median"), ind_r60=("r60", "median"))
        ind["ind_score"] = ind["ind_r20"].rank(pct=True) + ind["ind_r60"].rank(pct=True)
        ind = ind.sort_values(["ind_score", "industry"], ascending=[False, True]).head(5)
        df = df[df["industry"].isin(set(ind["industry"]))].copy()
        if df.empty:
            return []

        df["score"] = df["r20"].rank() - df["r5"].rank()
        df = df.sort_values(["score", "code"], ascending=[False, True])

        picks = []
        counts = {}
        for r in df.itertuples(index=False):
            if counts.get(r.industry, 0) >= 1:
                continue
            sigma = min(max(float(r.sigma20), 0.01), 0.06)
            stop_px = round(r.close * (1 - 1.5 * sigma), 2)
            target_px = round(r.close * (1 + 3.0 * sigma), 2)
            entry_max = round(r.close * 1.03, 2)
            if not stop_px < entry_max < target_px:
                continue
            picks.append(Pick(
                code=r.code, name=r.name, score=float(r.score),
                entry_max=entry_max, stop=stop_px, target=target_px, hold_days=5,
                reason=(f"{r.industry}行业相对强度入选，个股20日{r.r20:+.1%}/5日{r.r5:+.1%}，"
                        f"60日{r.r60:+.1%}且站上60日均线{':'}→ 趋势过滤通过，"
                        f"全池回撤中位{dd_med:.1%}，σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
            counts[r.industry] = counts.get(r.industry, 0) + 1
            if len(picks) >= self.daily_picks:
                break
        return picks


STRATEGY = IndRsTrendFilter()
