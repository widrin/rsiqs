"""假设：A 股行业动量的持续性来自公募相对排名考核下的行业级羊群配置，这种通道在「行业成交额相对前 60 日温和或未放大」时更稳定；一旦行业成交额相对前 60 日显著放大（>1.15 倍），意味着散户换手与情绪过热，随后行业内部往往出现回吐和分化，行业动量随即衰减，此时继续追该行业龙头会吃亏。因此在现任骨架不变的前提下：(1) 行业选择仍按 rank(r20)+rank(r60) 取前 5，但要求行业成交额 20 日均 / 60 日均 < 1.15；(2) 个股打分保持 rank(r20)-rank(r5)，但额外排除行业内 r20 涨幅第一名，避免追已被拥挤的头部。经济理由：行业层面的放量是情绪/换手过热的代理，与「放量」个股不同，行业放量反映行业的散户参与度，比个股层面更能代表羊群消退的信号。与现任的差异：只增加行业放量过滤和头部排除两条硬条件，其余（刹车、选股打分、持仓参数、每日1只）与现任完全一致，是干净的对照变体。何时失效：(1) 强势上涨初期行业普遍放量，此时排队「未放量」的行业会错过最强主升浪；(2) 结构性行情中只有 1-2 个行业有量能支撑，排除后剩下弱势行业，反而拖累。# 参数均为整数（5/20/60）。"""
import math

import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class IndMomoDryup:
    name = "ind_momo_dryup_2613"
    min_rows = 60
    slow_rows = 250
    min_amount = 1e8
    daily_picks = 1
    dd_stop = 0.30
    dd_slow = 0.22
    ind_amt_ratio_max = 1.15

    def select(self, view: DataView) -> list[Pick]:
        self.last_diagnostics = {"stage": "universe_filter", "eligible": 0}
        rows = []
        dds = []
        industry_amt_ratio_sum = {}
        industry_amt_ratio_cnt = {}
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
            amount = h["amount"]
            avg20 = float(amount.iloc[-20:].mean())
            avg60 = float(amount.iloc[-60:].mean())
            industry = view.industry(code) or "未知"
            rows.append({"code": code, "name": name, "industry": industry, "close": close,
                         "r20": r20, "r5": r5, "r60": r60, "above60": close > ma60,
                         "sigma20": sigma20, "sigma60": sigma60, "amt20": avg20, "amt60": avg60})
            # 行业成交额比（用全池行业成分股聚合）
            if industry != "未知" and avg60 > 0 and math.isfinite(avg20) and math.isfinite(avg60):
                key = industry
                industry_amt_ratio_sum[key] = industry_amt_ratio_sum.get(key, 0.0) + avg20 / avg60
                industry_amt_ratio_cnt[key] = industry_amt_ratio_cnt.get(key, 0) + 1
        if len(rows) < 50 or len(dds) < 50:
            self.last_diagnostics = {"stage": "minimum_sample", "eligible": len(rows), "drawdown_samples": len(dds)}
            return []

        df = pd.DataFrame(rows)
        breadth = float(df["above60"].mean())
        mkt20 = float(df["r20"].median())
        dd_med = float(pd.Series(dds).median())
        self.last_diagnostics = {"stage": "market_filter", "eligible": len(rows), "breadth": breadth,
                                 "market_return_20d": mkt20, "median_drawdown": dd_med}
        if not (math.isfinite(breadth) and math.isfinite(dd_med)):
            self.last_diagnostics["reason"] = "non_finite_market_metrics"
            return []
        if dd_med >= self.dd_stop:
            self.last_diagnostics["reason"] = "drawdown_stop"
            return []
        if dd_med >= self.dd_slow and view.asof.toordinal() % 2 == 1:
            self.last_diagnostics["reason"] = "slow_drawdown_alternating_brake"
            return []

        ind = df.groupby("industry", as_index=False).agg(
            ind_r20=("r20", "median"), ind_r60=("r60", "median"))
        ind["ind_score"] = ind["ind_r20"].rank(pct=True) + ind["ind_r60"].rank(pct=True)
        # 行业成交额比（用成分股平均比例，避免大票主导小行业）
        ratios = {}
        for k, s in industry_amt_ratio_sum.items():
            cnt = industry_amt_ratio_cnt.get(k, 0)
            if cnt > 0:
                ratios[k] = s / cnt
        ind["ind_amt_ratio"] = ind["industry"].map(lambda x: ratios.get(x, 1.0))
        ind["ind_amt_ratio"] = ind["ind_amt_ratio"].fillna(1.0)
        ind = ind[ind["ind_amt_ratio"] < self.ind_amt_ratio_max]
        ind = ind.sort_values(["ind_score", "industry"], ascending=[False, True]).head(5)
        self.last_diagnostics["eligible_industries"] = int(len(ind))
        if ind.empty:
            self.last_diagnostics["stage"] = "industry_filter"
            self.last_diagnostics["reason"] = "no_selected_industries"
            return []

        selected_inds = set(ind["industry"])
        df = df[df["industry"].isin(selected_inds)].copy()
        if df.empty:
            return []
        # 排除行业内 r20 第一名（头部追高）
        df["ind_r20_rank"] = df.groupby("industry")["r20"].rank(ascending=False, method="min")
        df = df[df["ind_r20_rank"] > 1]
        if df.empty:
            self.last_diagnostics["stage"] = "ranking"
            self.last_diagnostics["reason"] = "all_excluded_as_top_in_industry"
            return []
        df["score"] = df["r20"].rank() - df["r5"].rank()
        df = df.sort_values(["score", "code"], ascending=[False, True])

        picks = []
        for r in df.itertuples(index=False):
            sigma = min(max(float(r.sigma20), 0.01), 0.06)
            stop_px = round(r.close * (1 - 1.5 * sigma), 2)
            target_px = round(r.close * (1 + 3.0 * sigma), 2)
            entry_max = round(r.close * 1.03, 2)
            if not stop_px < entry_max < target_px:
                continue
            ratios_v = ratios.get(r.industry, 1.0)
            picks.append(Pick(
                code=r.code, name=r.name, score=float(r.score),
                entry_max=entry_max, stop=stop_px, target=target_px, hold_days=5,
                reason=(f"{r.industry}行业相对强度入选（行业成交额20/60日均{ratios_v:.2f}<1.15，未过热），"
                        f"个股在行业内排名{r.ind_r20_rank:.0f}（排除头部），个股20日{r.r20:+.1%}、5日{r.r5:+.1%}，"
                        f"全池广度{breadth:.0%}、20日中位{mkt20:+.1%}、回撤中位{dd_med:.1%}，"
                        f"σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
            if len(picks) >= self.daily_picks:
                break
        self.last_diagnostics = {**self.last_diagnostics, "stage": "ranking", "ranked": len(df),
                                 "selected": len(picks), "reason": None if picks else "no_tradeable_pick"}
        return picks


STRATEGY = IndMomoDryup()
