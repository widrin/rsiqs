"""假设：A 股散户主导，高波动股被过度追捧、低波动股长期被低估风险，低波动异象在中长期很稳定；而 T+1 且开盘成交的模拟盘下，高波动股隔夜跳空风险直接转化为滑点与止损，代价更高。因此在行业相对强度 + 中期动量减短期反转的骨架上，加一道低波动过滤，保留 20 日波动率处于全池中位数以下的股票，应能在不牺牲动量 alpha 的前提下改善风险调整收益和最大回撤。
与现任差异：行业选择与 20/60 动量打分完全沿用现任，仅在最终候选池上加低波动筛选并把σ止损改为 1.5σ/3σ；保留与现任相同的 0.30/0.22 双档回撤刹车以保证可比。
失效环境：市场进入高波动的反弹/主题行情时，低波动过滤会踏空强弹性股票，此时相对沪深300可能落后；低波动异象在流动性极差的股票上更明显但不可交易，靠 min_amount 过滤。
"""
import math

import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class IndRsLowVol:
    name = "ind_rs_lowvol_tilt_2612"
    min_rows = 60
    slow_rows = 120
    min_amount = 1e8
    dd_stop = 0.30
    dd_slow = 0.22
    daily_picks = 2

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
                    and math.isfinite(ma60) and math.isfinite(sigma20) and ma60 > 0
                    and sigma20 > 0):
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

        sigma_med = float(df["sigma20"].median())
        if not math.isfinite(sigma_med):
            return []
        df = df[df["sigma20"] <= sigma_med].copy()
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
                        f"20日波动{r.sigma20:.1%}低于全池中位{sigma_med:.1%}，"
                        f"全池回撤中位{dd_med:.1%}，σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
            counts[r.industry] = counts.get(r.industry, 0) + 1
            if len(picks) >= self.daily_picks:
                break
        return picks


STRATEGY = IndRsLowVol()
