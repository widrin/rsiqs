"""假设：
股票在低波动整理（振幅收缩）后，往往选择方向；若整理期间价格维持在20日均线上方、且20日涨幅不为负，则更可能是上行突破前的蓄势，未来一周的风险调整收益更高。
经济学理由：振幅收缩意味着多空分歧收敛、交易成本与情绪波动降低，一旦有新信息进入，价格沿既有趋势方向突破的概率更大（波动率聚集与低波动异象）。
为什么没被套利掉：波动收缩是量价结构特征，个股层面噪音大，需要结合趋势过滤；散户偏好高波动投机，低波动蓄势的票被系统性低估。
与现任策略差异：现任用行业相对强度+动量/反转打分，本策略只看个股自身振幅结构（10日TR/60日TR）与均线站上情况，不依赖行业或市场状态，信号低相关。
失效环境：系统性下跌初期或盘中阴跌放量时，收缩后的突破可能向下，止损代价较大；此时靠 σ 止损与短持有期限制损失。
实现：过滤 ST、涨停、低流动性；要求 20日收益>-2% 且收盘>20日均线；按 (1 - TR10/TR60) 打分选前3只，σ自适应止损止盈，持有5日。
"""
import math

import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class RangeContract:
    name = "range_contract_2611"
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
            if not h["amount"].iloc[-20:].mean() >= self.min_amount:
                continue
            last = h.iloc[-1]
            close, prev = float(last["close"]), float(last["prev_close"])
            if not (math.isfinite(close) and math.isfinite(prev) and close > 0 and prev > 0):
                continue
            up, _ = limit_prices(code, name, prev, view.asof)
            if at_limit_up(close, up):
                continue
            o = h["open"].astype(float)
            hi = h["high"].astype(float)
            lo = h["low"].astype(float)
            c = h["close"].astype(float)
            pc = h["prev_close"].astype(float)
            if (o <= 0).any() or (c <= 0).any() or (pc <= 0).any():
                continue
            tr = pd.concat([hi - lo, (hi - pc).abs(), (lo - pc).abs()], axis=1).max(axis=1)
            tr10 = float(tr.iloc[-10:].mean())
            tr60 = float(tr.iloc[-60:].mean())
            if not (math.isfinite(tr10) and math.isfinite(tr60) and tr60 > 0):
                continue
            ratio = tr10 / tr60
            ret20 = float(c.iloc[-1] / c.iloc[-21] - 1.0)
            ma20 = float(c.iloc[-20:].mean())
            if not (math.isfinite(ret20) and math.isfinite(ma20) and ma20 > 0):
                continue
            if ret20 < -0.02 or close <= ma20:
                continue
            dr = c.pct_change().dropna()
            sigma = float(dr.std()) if len(dr) else 0.0
            if not (math.isfinite(sigma) and sigma > 0):
                continue
            rows.append({"code": code, "name": name, "close": close, "ratio": ratio,
                         "ret20": ret20, "sigma": sigma})
        if len(rows) < 30:
            return []
        df = pd.DataFrame(rows)
        df["score"] = 1.0 - df["ratio"]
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
                reason=(f"10/60日真实波幅比{r.ratio:.2f}（收缩），收盘站上20日均线，"
                        f"20日涨幅{r.ret20:+.1%}，σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
        return picks


STRATEGY = RangeContract()
