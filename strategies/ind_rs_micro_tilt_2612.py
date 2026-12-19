"""假设：现任 ind_rs_adaptive3c 的个股打分 rank(r20)-rank(r5) 只用了收盘价比率，忽略了同一价格走势下的『资金真实承接』与『量能变化』。
经济学理由：A股 T+1 与集合竞价使隔夜跳空含较多散户情绪，日内连续竞价（开盘→收盘）的持续走强才代表真实资金流入；同时近5日成交额相对近60日温和放大代表增量资金进入而非缩量博弈。这两个信号在横截面上与价格比率正交，且需要逐日跟踪、难以被简单因子套利。
与现任差异：骨架（行业中位 r20+r60 前5行业、行业内 rank(r20)-rank(r5)、每日1只、1.5σ/3σ 止损止盈、5日持有、全池中位回撤刹车 0.30/0.22）完全保留，仅在最终排序分上加两个标准化的小权重正交项。
失效环境：市场整体缩量、日内承接由被动指数调仓或 ETF 申赎驱动时，该信号会失效；极端单边下跌中日内承接可能只是抄底盘而继续下跌，此时依赖回撤刹车控制。
"""
import math

import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class IndRsMicroTilt:
    name = "ind_rs_micro_tilt_2612"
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
            amt = hs["amount"]
            if len(amt) < 60:
                continue
            if not amt.iloc[-20:].mean() >= self.min_amount:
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
            sigma60 = float(daily_ret.std())
            if not (math.isfinite(r20) and math.isfinite(r5) and math.isfinite(r60)
                    and math.isfinite(ma60) and math.isfinite(sigma20)
                    and math.isfinite(sigma60) and ma60 > 0 and sigma20 > 0 and sigma60 > 0):
                continue
            o = h["open"]
            intraday = (c / o - 1.0)
            id_ok = intraday.iloc[-10:].dropna()
            if len(id_ok) < 10:
                continue
            intraday_mean = float(id_ok.mean())
            amt5 = float(amt.iloc[-5:].mean())
            amt60 = float(amt.iloc[-60:].mean())
            if not (math.isfinite(intraday_mean) and amt60 > 0):
                continue
            vol_ratio = amt5 / amt60
            if not math.isfinite(vol_ratio):
                continue
            peak = float(hs["close"].max())
            if math.isfinite(peak) and peak > 0:
                dds.append(max(0.0, 1.0 - close / peak))
            industry = view.industry(code) or "未知"
            rows.append({"code": code, "name": name, "industry": industry, "close": close,
                         "r20": r20, "r5": r5, "r60": r60, "above60": close > ma60,
                         "sigma20": sigma20, "sigma60": sigma60,
                         "intraday": intraday_mean, "vol_ratio": vol_ratio})
        if len(rows) < 50 or len(dds) < 50:
            return []

        df = pd.DataFrame(rows)
        breadth = float(df["above60"].mean())
        mkt20 = float(df["r20"].median())
        dd_med = float(pd.Series(dds).median())
        if not (math.isfinite(breadth) and math.isfinite(dd_med)):
            return []
        if dd_med >= self.dd_stop:
            return []
        if dd_med >= self.dd_slow and view.asof.toordinal() % 2 == 1:
            return []

        offensive = breadth >= 0.55 or mkt20 >= 0.02
        regime = "进攻" if offensive else "中性"

        ind = df.groupby("industry", as_index=False).agg(
            ind_r20=("r20", "median"), ind_r60=("r60", "median"))
        ind["ind_score"] = ind["ind_r20"].rank(pct=True) + ind["ind_r60"].rank(pct=True)
        ind = ind.sort_values(["ind_score", "industry"], ascending=[False, True]).head(5)

        df = df[df["industry"].isin(set(ind["industry"]))].copy()
        if df.empty:
            return []

        base = df["r20"].rank() - df["r5"].rank()
        intra_rank = df["intraday"].rank(pct=True)
        vr_rank = df["vol_ratio"].rank(pct=True)
        df["score"] = base + 0.25 * intra_rank + 0.10 * vr_rank
        df = df.sort_values(["score", "code"], ascending=[False, True])

        industry_cap = 2 if regime == "进攻" else 1
        picks = []
        counts = {}
        for r in df.itertuples(index=False):
            if counts.get(r.industry, 0) >= industry_cap:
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
                reason=(f"{regime}档：广度{breadth:.0%}、全池20日中位{mkt20:+.1%}，"
                        f"{r.industry}行业相对强度入选，个股20日{r.r20:+.1%}、5日{r.r5:+.1%}，"
                        f"10日日内承接{r.intraday:+.2%}/日、5日量能{r.vol_ratio:.2f}倍，"
                        f"σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
            counts[r.industry] = counts.get(r.industry, 0) + 1
            if len(picks) >= self.daily_picks:
                break
        return picks


STRATEGY = IndRsMicroTilt()
