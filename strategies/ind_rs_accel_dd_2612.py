"""假设：行业加速度选行业（rank(r20)+rank(r60)+rank(r20-r60/3)）能提升 train 夏普，但它在调整段的失效来自弱势行情里加速度项把仓位推向『刚启动即补跌』的行业；把全池中位回撤刹车提前（0.25 硬停 / 0.18 隔日停）并在中性档只保留行业分前 3，可在基本保持 train/val 的同时降低弱势段回撤。
经济学理由：加速度项识别的是资金刚开始轮入的行业，这类行业在系统性下跌中缺少存量机构筹码支撑、补跌更快；回撤刹车与行业集中度收紧是最直接的风险预算旋钮，不改变 alpha 来源，只改变它在什么行情下暴露。
与现任差异：行业打分加入加速度项（同 ind_rs_acceleg_2612），但回撤刹车阈值从 0.30/0.22 提前到 0.25/0.18，中性档候选行业由前 5 收紧到前 3；个股 rank(r20)-rank(r5)、每日 1 只、1.5σ/3σ 止损止盈、5 日持有不变。
失效环境：快速 V 型反弹中提前刹车会踏空修复初期；若回撤中位数长期处于 0.18 以上，策略会长期低仓位，此时相对沪深300 的超额主要来自少亏而非选股。
"""
import math

import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class IndRsAccelDd:
    name = "ind_rs_accel_dd_2612"
    min_rows = 60
    slow_rows = 250
    min_amount = 1e8
    daily_picks = 1
    dd_stop = 0.25
    dd_slow = 0.18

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
            sigma60 = float(daily_ret.std())
            if not (math.isfinite(r20) and math.isfinite(r5) and math.isfinite(r60)
                    and math.isfinite(ma60) and math.isfinite(sigma20)
                    and math.isfinite(sigma60) and ma60 > 0 and sigma20 > 0 and sigma60 > 0):
                continue
            peak = float(hs["close"].max())
            if math.isfinite(peak) and peak > 0:
                dds.append(max(0.0, 1.0 - close / peak))
            industry = view.industry(code) or "未知"
            rows.append({"code": code, "name": name, "industry": industry, "close": close,
                         "r20": r20, "r5": r5, "r60": r60, "above60": close > ma60,
                         "sigma20": sigma20, "sigma60": sigma60})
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
        ind["ind_accel"] = ind["ind_r20"] - ind["ind_r60"] / 3.0
        ind["ind_score"] = (ind["ind_r20"].rank(pct=True)
                             + ind["ind_r60"].rank(pct=True)
                             + ind["ind_accel"].rank(pct=True))
        ind = ind.sort_values(["ind_score", "industry"], ascending=[False, True])
        top_k = 5 if offensive else 3
        ind = ind.head(top_k)

        df = df[df["industry"].isin(set(ind["industry"]))].copy()
        if df.empty:
            return []

        df["score"] = df["r20"].rank() - df["r5"].rank()
        df = df.sort_values(["score", "code"], ascending=[False, True])

        industry_cap = 2 if offensive else 1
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
                reason=(f"{regime}档：广度{breadth:.0%}、全池20日中位{mkt20:+.1%}、回撤中位{dd_med:.1%}，"
                        f"{r.industry}行业加速度入选（前{top_k}），个股20日{r.r20:+.1%}、5日{r.r5:+.1%}，"
                        f"σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
            counts[r.industry] = counts.get(r.industry, 0) + 1
            if len(picks) >= self.daily_picks:
                break
        return picks


STRATEGY = IndRsAccelDd()
