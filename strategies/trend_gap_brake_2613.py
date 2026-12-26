"""假设：现任 ind_rs_adaptive3c 用「全池回撤中位」作为唯一风险刹车信号，是事后指标——回撤中位达 0.30 才停止，0.22 才隔日减仓，已经在深度回撤途中。A 股散户抱团的瓦解往往先在全池宽度（收盘>60日均线的比例）中出现，5 日内下滑 10 个百分点以上，而此时指数只是温和回落、回撤中位还不到刹车阈值。因此在现任骨架不动、个股打分不动、行业选择不动的前提下，增加「宽度 5 日恶化 ≥10pp 且全池 20 日中位为负」这一领先信号，触发隔日交替刹车（可避免连续空仓与反复进出）。经济理由：全池宽度是散户持仓盈亏状态的近似，宽度快速恶化时散户赎回/被动减仓会带来后续 2~3 日的抛压，先于个股回撤中位反映。与现任的差异：不修改行业/个股选股核心，只增加一个基于宽度动量的、与回撤中位不共线的刹车通道。何时失效：指数被权重股撑起、中小盘却在阴跌时（宽度先跌、指数不跌），此信号会提前空仓，损失反弹初期收益；反之在政策底快速反转的 V 型里也会错过第一时间。"""
import math

import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class TrendGapBrake:
    name = "trend_gap_brake_2613"
    min_rows = 60
    slow_rows = 250
    min_amount = 1e8
    daily_picks = 1
    dd_stop = 0.30
    dd_slow = 0.22
    breadth_drop = 0.10

    def select(self, view: DataView) -> list[Pick]:
        self.last_diagnostics = {"stage": "universe_filter", "eligible": 0}
        rows = []
        dds = []
        breadth_hist = []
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
            breadth_hist.append(1.0 if close > ma60 else 0.0)
            industry = view.industry(code) or "未知"
            rows.append({"code": code, "name": name, "industry": industry, "close": close,
                         "r20": r20, "r5": r5, "r60": r60, "above60": close > ma60,
                         "sigma20": sigma20, "sigma60": sigma60})
        if len(rows) < 50 or len(dds) < 50:
            self.last_diagnostics = {"stage": "minimum_sample", "eligible": len(rows), "drawdown_samples": len(dds)}
            return []

        df = pd.DataFrame(rows)
        breadth = float(df["above60"].mean())
        mkt20 = float(df["r20"].median())
        dd_med = float(pd.Series(dds).median())

        # 宽度动量：全池 5 日前的宽度估算。用个股 5 日前的收盘对当前 60 日均线做近似（近似不完美，
        # 但方向一致即可；不引入额外 history 以避免耗时）。
        rows_prev = []
        for r in df.itertuples(index=False):
            hs = view.history(r.code, self.min_rows + 5)
            if len(hs) < self.min_rows + 5:
                continue
            c = hs["close"]
            five_ago = float(c.iloc[-6])
            ma60_now = float(c.iloc[-60:].mean())
            if ma60_now > 0:
                rows_prev.append(1.0 if five_ago > ma60_now else 0.0)
        breadth_prev = float(sum(rows_prev) / len(rows_prev)) if rows_prev else breadth
        breadth_drop = breadth_prev - breadth

        self.last_diagnostics = {"stage": "market_filter", "eligible": len(rows), "breadth": breadth,
                                 "breadth_prev": breadth_prev, "breadth_drop": breadth_drop,
                                 "market_return_20d": mkt20, "median_drawdown": dd_med,
                                 "dd_stop": self.dd_stop, "dd_slow": self.dd_slow}
        if not (math.isfinite(breadth) and math.isfinite(dd_med) and math.isfinite(breadth_drop)):
            self.last_diagnostics["reason"] = "non_finite_market_metrics"
            return []
        if dd_med >= self.dd_stop:
            self.last_diagnostics["reason"] = "drawdown_stop"
            return []
        # 宽度快速恶化 + 全池中位为负：领先刹车信号（隔日交替）
        if breadth_drop >= self.breadth_drop and mkt20 < 0.0 and view.asof.toordinal() % 2 == 1:
            self.last_diagnostics["reason"] = "breadth_breakdown_brake"
            return []
        if dd_med >= self.dd_slow and view.asof.toordinal() % 2 == 1:
            self.last_diagnostics["reason"] = "slow_drawdown_alternating_brake"
            return []

        offensive = breadth >= 0.55 or mkt20 >= 0.02
        regime = "进攻" if offensive else "中性"

        ind = df.groupby("industry", as_index=False).agg(
            ind_r20=("r20", "median"), ind_r60=("r60", "median"))
        ind["ind_score"] = ind["ind_r20"].rank(pct=True) + ind["ind_r60"].rank(pct=True)
        ind = ind.sort_values(["ind_score", "industry"], ascending=[False, True]).head(5)

        df = df[df["industry"].isin(set(ind["industry"]))].copy()
        if df.empty:
            self.last_diagnostics["stage"] = "industry_filter"
            self.last_diagnostics["reason"] = "no_selected_industries"
            return []

        df["score"] = df["r20"].rank() - df["r5"].rank()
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
                reason=(f"{regime}档：广度{breadth:.0%}(5日变化{breadth_drop:+.0%})、全池20日中位{mkt20:+.1%}，"
                        f"{r.industry}行业相对强度入选，个股20日{r.r20:+.1%}、5日{r.r5:+.1%}，"
                        f"60日波动{r.sigma60:.1%}，全池回撤中位{dd_med:.1%}，σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
            counts[r.industry] = counts.get(r.industry, 0) + 1
            if len(picks) >= self.daily_picks:
                break
        self.last_diagnostics = {**self.last_diagnostics, "stage": "ranking", "ranked": len(df),
                                 "selected": len(picks), "reason": None if picks else "no_tradeable_pick"}
        return picks


STRATEGY = TrendGapBrake()
