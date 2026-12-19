"""假设：行业加速度打分（rank(r20)+rank(r60)+rank(r20-r60/3)）已在 train/val 证明是有效结构，但个股层仍用全池 rank(r20)-rank(r5)，其中 rank(r20) 与刚刚选出的行业动量高度共线——等于在行业 beta 上再押注一次，选到的是“随行业一起涨”的股票而不是行业内的真龙头。改用行业中性相对强度（个股 20 日涨幅减去所属行业 r20 中位，再与 -rank(r5) 合成）可在已选强势行业内挑出相对领先者，去掉重复的行业 beta 暴露。
经济学理由：行业轮动由机构分批调仓驱动，资金先进入行业再在行业内扩散；行业内的相对领先者通常先获得增量资金、后续延续性更强（行业内信息扩散有先后）。行业内相对强度是横截面比较，天然对行业整体 beta 免疫，不易被简单的全池动量因子套利。
与现任差异：行业打分加入加速度项（同 ind_rs_acceleg_2612），个股打分由全池 rank(r20)-rank(r5) 改为 rank(r20 - 行业r20中位) - rank(r5)；回撤刹车 0.30/0.22、每日 1 只、1.5σ/3σ 止损止盈、5 日持有、进攻档每行业最多 2 只全部保持。
失效环境：行业内部高度同质（如银行、公用事业）时行业内相对强度噪声大、区分度低，此时退化为接近随机的行业内选股；行业整体急跌时行业内领先者也会补跌，依赖回撤刹车控制。
"""
import math

import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class IndRsAccelNeutral:
    name = "ind_rs_accel_neutral_2613"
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
        ind = ind.sort_values(["ind_score", "industry"], ascending=[False, True]).head(5)
        ind_med = {str(k): float(v) for k, v in zip(ind["industry"], ind["ind_r20"])}
        if not ind_med:
            return []

        df = df[df["industry"].isin(set(ind["industry"]))].copy()
        if df.empty:
            return []

        df["ind_med"] = [ind_med.get(str(x), 0.0) for x in df["industry"]]
        df["rel20"] = df["r20"] - df["ind_med"]
        df["score"] = df["rel20"].rank() - df["r5"].rank()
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
                        f"{r.industry}行业加速度入选，个股行业内相对强度{r.rel20:+.1%}（20日{r.r20:+.1%}）、5日{r.r5:+.1%}，"
                        f"σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
            counts[r.industry] = counts.get(r.industry, 0) + 1
            if len(picks) >= self.daily_picks:
                break
        return picks


STRATEGY = IndRsAccelNeutral()
