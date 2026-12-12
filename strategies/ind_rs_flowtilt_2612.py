"""假设：现有行业相对强度（20/60日行业中位）+ 中期动量减短期反转是有效的 alpha 源，但纯价格比率打分忽略了「增量资金」与「真实承接」两个微观结构维度。近 10 日成交额/近 60 日成交额的中位数温和放大（不是暴量）代表机构分批建仓或资金持续流入；近 10 日平均日内收益（收盘/开盘-1）为正代表盘中而非隔夜的情绪推动，是更真实的买盘。两者需要逐日跟踪量能结构，难以被简单价格动量套利，且与价格比率打分相关性低，可提供正交增量。
与现任差异：保留行业选择与 20/60 动量骨架，但行业内最终排序加入量能趋势与日内承接，且回撤刹车放宽到 0.32 以避免与刹车变体重叠，主要检验增量信息本身的贡献。
失效环境：市场进入极端缩量普跌或资金整体撤离时，量能信号会系统性失效；小票上的量能噪声大，靠 min_amount 过滤。
"""
import math

import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class IndRsFlowTilt:
    name = "ind_rs_flowtilt_2612"
    min_rows = 60
    slow_rows = 120
    min_amount = 1e8
    dd_stop = 0.32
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
            o = h["open"]
            amt = h["amount"]
            r20 = float(c.iloc[-1] / c.iloc[-21] - 1)
            r5 = float(c.iloc[-1] / c.iloc[-6] - 1)
            r60 = float(c.iloc[-1] / c.iloc[0] - 1)
            ma60 = float(c.mean())
            amt_short = float(amt.iloc[-10:].mean())
            amt_long = float(amt.iloc[-60:].mean())
            if not (math.isfinite(amt_short) and math.isfinite(amt_long) and amt_long > 0):
                continue
            amt_ratio = amt_short / amt_long
            intraday = (c.iloc[-10:] / o.iloc[-10:] - 1.0).dropna()
            if len(intraday) < 5:
                continue
            day_str = float(intraday.mean())
            daily_ret = c.pct_change().dropna()
            sigma20 = float(daily_ret.iloc[-20:].std())
            if not (math.isfinite(r20) and math.isfinite(r5) and math.isfinite(r60)
                    and math.isfinite(ma60) and math.isfinite(sigma20) and ma60 > 0
                    and sigma20 > 0 and math.isfinite(day_str) and math.isfinite(amt_ratio)):
                continue
            peak = float(hs["close"].max())
            if math.isfinite(peak) and peak > 0:
                dds.append(max(0.0, 1.0 - close / peak))
            industry = view.industry(code) or "未知"
            rows.append({"code": code, "name": name, "industry": industry, "close": close,
                         "r20": r20, "r5": r5, "r60": r60, "amt_ratio": amt_ratio,
                         "day_str": day_str, "sigma20": sigma20})
        if len(rows) < 50 or len(dds) < 50:
            return []

        df = pd.DataFrame(rows)
        dd_med = float(pd.Series(dds).median())
        if not math.isfinite(dd_med):
            return []
        if dd_med >= self.dd_stop:
            return []

        ind = df.groupby("industry", as_index=False).agg(
            ind_r20=("r20", "median"), ind_r60=("r60", "median"))
        ind["ind_score"] = ind["ind_r20"].rank(pct=True) + ind["ind_r60"].rank(pct=True)
        ind = ind.sort_values(["ind_score", "industry"], ascending=[False, True]).head(5)
        df = df[df["industry"].isin(set(ind["industry"]))].copy()
        if df.empty or len(df) < 10:
            return []

        df["score"] = (df["r20"].rank() - df["r5"].rank()
                       + 0.5 * df["amt_ratio"].rank()
                       + 0.5 * df["day_str"].rank())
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
                reason=(f"行业{r.industry}相对强度入选，个股20日{r.r20:+.1%}/5日{r.r5:+.1%}，"
                        f"近10日成交额/60日{r.amt_ratio:.2f}，近10日日内承接{r.day_str:+.2%}，"
                        f"全池回撤中位{dd_med:.1%}，σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
            counts[r.industry] = counts.get(r.industry, 0) + 1
            if len(picks) >= self.daily_picks:
                break
        return picks


STRATEGY = IndRsFlowTilt()
