"""假设：现任 ind_rs_adaptive3c_2611 的 score = rank(r20) - rank(r5) 组合中，alpha 可能主要来自短期反转项，而非中期动量项。理由：A 股散户主导、T+1 约束使短期过度反应后修正成为稳定的横截面收益，而 r20 顺势在两档刹车后的有限暴露中贡献有限。若只用 rank(r5) 最低 + 行业内 1 只 + 行业 top3，train/val 仍接近门槛，则验证这一分解并可简化策略。

经济学理由：T+1 约束下散户当日追涨的股票次日面临卖不出的压力，5 日内自然修复；该效应在每个 5 日窗口发生，比 20 日动量更稳定。

与现任差异：完全去掉 r20 顺势打分，只用 r5 反转排序；行业 top3（更集中）；其余（每日 1 只、0.30/0.22 双档刹车、1.5σ/3σ/5 日）与现任一致。

失效环境：市场进入强中期动量延续行情时，纯反转会踏空并跑输；稳健性完全依赖 5 日反转的持续性。"""
import math

import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class IndRsR5Revert:
    name = "ind_rs_r5revert_2612"
    min_rows = 60
    slow_rows = 250
    min_amount = 1e8
    daily_picks = 1
    top_industries = 3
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
            daily_ret = c.pct_change().dropna()
            sigma20 = float(daily_ret.iloc[-20:].std())
            if not (math.isfinite(r20) and math.isfinite(r5) and math.isfinite(r60)
                    and math.isfinite(sigma20) and sigma20 > 0):
                continue
            peak = float(hs["close"].max())
            if math.isfinite(peak) and peak > 0:
                dds.append(max(0.0, 1.0 - close / peak))
            industry = view.industry(code) or "未知"
            rows.append({"code": code, "name": name, "industry": industry, "close": close,
                         "r20": r20, "r5": r5, "r60": r60, "sigma20": sigma20})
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

        ind = df.groupby("industry", as_index=False).agg(
            ind_r20=("r20", "median"), ind_r60=("r60", "median"))
        ind["ind_score"] = ind["ind_r20"].rank(pct=True) + ind["ind_r60"].rank(pct=True)
        ind = ind.sort_values(["ind_score", "industry"], ascending=[False, True]).head(self.top_industries)
        df = df[df["industry"].isin(set(ind["industry"]))].copy()
        if df.empty:
            return []

        # 纯反转排序：r5 越低分越高
        df["score"] = -df["r5"].rank()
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
                reason=(f"{r.industry}行业相对强度入选，纯5日反转打分：5日{r.r5:+.1%}、20日{r.r20:+.1%}，"
                        f"全池回撤中位{dd_med:.1%}，σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
            counts[r.industry] = counts.get(r.industry, 0) + 1
            if len(picks) >= self.daily_picks:
                break
        return picks


STRATEGY = IndRsR5Revert()
