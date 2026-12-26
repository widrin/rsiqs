"""假设：历次变体（ind_rs_accel_*、ind_rs_micro_tilt_* 等）train 夏普不够或 val 好看但 train 差，共同的病根是中性档在弱市里也强行选股，选到一堆刚启动即补跌的行业，拖低了 train 夏普与回撤。而全池 20 日中位在 5 日内上升（趋势向上）与广度≥0.50 同时成立时，A 股的行业动量有最强的延续性——此时既有参与度（宽度），又有方向（中位向上），两者缺一不可。因此在现任骨架（行业 r20+r60 取前 5、个股 rank(r20)-rank(r5)、1.5σ/3σ/5日、深回撤刹车 0.30/0.22）不变的前提下，用一个硬确认的进攻档替代「或」逻辑：
- 广度 ≥ 0.50 且 全池 20 日中位 > 0 且 全池 20 日中位在 5 日前更低（即 20 日中位在上升）；
- 不满足的交易日空仓（不做中性档）。
经济理由：T+1 下散户追涨的最直接形式就是「全池向上且宽度扩大」，行业动量较难被套利；反之，宽度窄、中位下滑的弱市里行业动量的延续性依赖少数资金抱团，容易被反转，强行交易等于送钱。与现任的差异：把「进攻 or 中性」两档改为单一的「确认后进攻」，其余全不变。何时失效：牛市中段一旦 20 日中位在横盘震荡里短暂下探，会空仓几日错过 V 型反弹；熊市里因宽度不足，全年多数时间空仓，相对基准保住而放弃可能的反弹 alpha；如果基准在空仓期继续上涨，会损失相对收益。"""
import math

import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class BreadthConfirm:
    name = "breadth_confirm_2613"
    min_rows = 60
    slow_rows = 250
    min_amount = 1e8
    daily_picks = 1
    dd_stop = 0.30
    dd_slow = 0.22

    def select(self, view: DataView) -> list[Pick]:
        self.last_diagnostics = {"stage": "universe_filter", "eligible": 0}
        rows = []
        dds = []
        r20_vals = []
        breadth_hist = []
        r20_hist_by_row = []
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
            # 5 日前的 r20（用同一 60 日窗口往前挪 5 天；h 有 60 行，5 天前的 20 日收益需要第 25 行到第 45 行）
            r20_5ago = float(c.iloc[-6] / c.iloc[-26] - 1) if len(c) >= 26 else float("nan")
            ma60 = float(c.mean())
            daily_ret = c.pct_change().dropna()
            sigma20 = float(daily_ret.iloc[-20:].std())
            sigma60 = float(daily_ret.std())
            if not (math.isfinite(r20) and math.isfinite(r5) and math.isfinite(r60)
                    and math.isfinite(r20_5ago) and math.isfinite(ma60)
                    and math.isfinite(sigma20) and math.isfinite(sigma60)
                    and ma60 > 0 and sigma20 > 0 and sigma60 > 0):
                continue
            peak = float(hs["close"].max())
            if math.isfinite(peak) and peak > 0:
                dds.append(max(0.0, 1.0 - close / peak))
            r20_vals.append(r20)
            r20_hist_by_row.append(r20_5ago)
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
        mkt20 = float(pd.Series(r20_vals).median())
        mkt20_5ago = float(pd.Series(r20_hist_by_row).median())
        dd_med = float(pd.Series(dds).median())
        self.last_diagnostics = {"stage": "market_filter", "eligible": len(rows), "breadth": breadth,
                                 "market_return_20d": mkt20, "market_return_20d_5ago": mkt20_5ago,
                                 "median_drawdown": dd_med}
        if not (math.isfinite(breadth) and math.isfinite(dd_med)
                and math.isfinite(mkt20) and math.isfinite(mkt20_5ago)):
            self.last_diagnostics["reason"] = "non_finite_market_metrics"
            return []
        if dd_med >= self.dd_stop:
            self.last_diagnostics["reason"] = "drawdown_stop"
            return []
        if dd_med >= self.dd_slow and view.asof.toordinal() % 2 == 1:
            self.last_diagnostics["reason"] = "slow_drawdown_alternating_brake"
            return []

        confirmed = (breadth >= 0.50) and (mkt20 > 0.0) and (mkt20 > mkt20_5ago)
        if not confirmed:
            self.last_diagnostics["reason"] = "breadth_confirm_not_met"
            return []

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

        picks = []
        counts = {}
        industry_cap = 2  # 确认后一律允许同行业两只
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
                reason=(f"宽度确认档：广度{breadth:.0%}、全池20日中位{mkt20:+.1%}（5日前{mkt20_5ago:+.1%}），"
                        f"{r.industry}行业相对强度入选，个股20日{r.r20:+.1%}、5日{r.r5:+.1%}，"
                        f"全池回撤中位{dd_med:.1%}，σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
            counts[r.industry] = counts.get(r.industry, 0) + 1
            if len(picks) >= self.daily_picks:
                break
        self.last_diagnostics = {**self.last_diagnostics, "stage": "ranking", "ranked": len(df),
                                 "selected": len(picks), "reason": None if picks else "no_tradeable_pick"}
        return picks


STRATEGY = BreadthConfirm()
