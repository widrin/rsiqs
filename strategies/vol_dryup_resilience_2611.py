"""假设：
成交额显著萎缩而价格仍维持在20日均线上方、20日涨幅为正，说明卖压枯竭而持有者惜售（筹码锁定），一旦有边际买盘即可上行；此类「缩量抗跌」股票未来一周的风险调整收益更高。
经济学理由：成交量是信息与分歧的度量，缩量下的价格韧性意味着缺乏抛售意愿，属于典型的低位筹码集中信号；散户主导市场中，放量常对应情绪高点，缩量维持强势更容易延续。
为什么没被套利掉：量能萎缩信号需要与价格趋势联立判断，单看缩量常常是下跌前兆，机构的量价因子多用放量突破，缩量+韧性的组合被忽视。
与现任策略差异：现任不关注量能结构，只用行业相对强度与价格动量/反转；本策略以成交额萎缩比例为核心信号并叠加趋势过滤，信号低相关。
失效环境：系统性下跌或行业利空扩散时，缩量可能演变为无量阴跌，止损应对；成长股集体失速的熊市段表现最差。
实现：过滤 ST、涨停、低流动性；要求 20日涨幅>0 且收盘>20日均线；按 1 - 5日均额/20日均额 打分，选前3只；σ自适应止损止盈，持有5日。
"""
import math

import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class VolDryupResilience:
    name = "vol_dryup_resilience_2611"
    min_rows = 60
    min_amount = 1e8
    top_n = 3

    def select(self, view: DataView) -> list[Pick]:
        rows = []
        for code in view.codes():
            name = view.name(code)
            if is_st(name):
                continue
            h = view.history(code, self.min_rows)
            if len(h) < self.min_rows or h.index[-1].date() != view.asof:
                continue
            amt = h["amount"].astype(float)
            if not amt.iloc[-20:].mean() >= self.min_amount:
                continue
            last = h.iloc[-1]
            close, prev = float(last["close"]), float(last["prev_close"])
            if not (math.isfinite(close) and math.isfinite(prev) and close > 0 and prev > 0):
                continue
            up, _ = limit_prices(code, name, prev, view.asof)
            if at_limit_up(close, up):
                continue
            c = h["close"].astype(float)
            if (c <= 0).any():
                continue
            amt5 = float(amt.iloc[-5:].mean())
            amt20 = float(amt.iloc[-20:].mean())
            if not (math.isfinite(amt5) and math.isfinite(amt20) and amt20 > 0):
                continue
            shrink = amt5 / amt20
            ret20 = float(c.iloc[-1] / c.iloc[-21] - 1.0)
            ma20 = float(c.iloc[-20:].mean())
            if not (math.isfinite(ret20) and math.isfinite(ma20) and ma20 > 0):
                continue
            if ret20 <= 0 or close <= ma20:
                continue
            dr = c.pct_change().dropna()
            sigma = float(dr.std()) if len(dr) else 0.0
            if not (math.isfinite(sigma) and sigma > 0):
                continue
            rows.append({"code": code, "name": name, "close": close, "shrink": shrink,
                         "ret20": ret20, "sigma": sigma})
        if len(rows) < 30:
            return []
        df = pd.DataFrame(rows)
        df["score"] = 1.0 - df["shrink"]
        df = df.sort_values(["score", "code"], ascending=[False, True]).head(self.top_n)
        picks = []
        for r in df.itertuples(index=False):
            sig = min(max(float(r.sigma), 0.01), 0.06)
            stop_px = round(r.close * (1 - 1.5 * sig), 2)
            target_px = round(r.close * (1 + 3.0 * sig), 2)
            entry_max = round(r.close * 1.025, 2)
            if not stop_px < entry_max < target_px:
                continue
            picks.append(Pick(
                code=r.code, name=r.name, score=float(r.score),
                entry_max=entry_max, stop=stop_px, target=target_px, hold_days=5,
                reason=(f"5日均额/20日均额{r.shrink:.2f}（缩量），20日涨幅{r.ret20:+.1%}"
                        f"且站上20日均线，σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
        return picks


STRATEGY = VolDryupResilience()
