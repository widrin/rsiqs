"""假设：
A股散户占比高、实行 T+1，日内追高的资金当天无法卖出，隔夜段（前收→次日开盘）的价格变动更多反映情绪、消息与流动性冲击，属于易反转的过度反应；而日内段（开盘→收盘）的走势反映真实资金承接与信息消化。
因此横截面上「近20日隔夜累计收益相对弱、日内累计收益相对强」的股票，未来一周风险调整收益更高，即存在隔夜-日内收益分解后的反转效应。
经济学理由：隔夜跳空常由情绪/新闻驱动，缺乏成交量验证；日内价格由连续竞价中的实际买卖力量决定，更接近信息效率价格。
为什么没被套利掉：该效应需要把每日收益拆成两段、序列长度20日，属于低频量价信号，机构因子库多关注整体动量/反转，散户无法做空也无法系统化；且T+1限制使隔夜过度反应的套利成本高。
与现任策略差异：现任（ind_rs_adaptive3c_2611）用行业相对强度+个股20日动量/5日反转选股，本策略完全不看行业、只看隔夜/日内收益结构，与其信号低相关。
失效环境：政策/主题驱动的连续涨停行情、或系统性风险释放时，隔夜强势可能延续，反转不成立。
实现：过滤 ST、涨停、低流动性；按 (日内收益分位 - 隔夜收益分位) 排序，选前3只，价格振幅自适应止损止盈，持有5日。
"""
import math

import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class OvernightIntraday:
    name = "overnight_intraday_2611"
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
            seg = h.iloc[-21:]
            o = seg["open"].astype(float)
            c = seg["close"].astype(float)
            pc = seg["prev_close"].astype(float)
            if len(o) < 21:
                continue
            if (o <= 0).any() or (c <= 0).any() or (pc <= 0).any():
                continue
            on_ret = o / pc - 1.0
            id_ret = c / o - 1.0
            on_cum = float((1.0 + on_ret).prod() - 1.0)
            id_cum = float((1.0 + id_ret).prod() - 1.0)
            ret20 = float(c.iloc[-1] / c.iloc[-21] - 1.0)
            if not (math.isfinite(on_cum) and math.isfinite(id_cum) and math.isfinite(ret20)):
                continue
            rows.append({"code": code, "name": name, "close": close, "on": on_cum,
                         "id": id_cum, "ret20": ret20})
        if len(rows) < 30:
            return []
        df = pd.DataFrame(rows)
        df["score"] = df["id"].rank(pct=True) - df["on"].rank(pct=True)
        df = df[df["score"] > 0]
        if df.empty:
            return []
        df = df.sort_values(["score", "code"], ascending=[False, True]).head(self.top_n)
        picks = []
        for r in df.itertuples(index=False):
            hist = view.history(r.code, 21)
            c = hist["close"].astype(float)
            dr = c.pct_change().dropna()
            sigma = float(dr.std()) if len(dr) else 0.0
            if not (math.isfinite(sigma) and sigma > 0):
                continue
            sig = min(max(sigma, 0.01), 0.06)
            stop_px = round(r.close * (1 - 1.5 * sig), 2)
            target_px = round(r.close * (1 + 3.0 * sig), 2)
            entry_max = round(r.close * 1.025, 2)
            if not stop_px < entry_max < target_px:
                continue
            picks.append(Pick(
                code=r.code, name=r.name, score=float(r.score),
                entry_max=entry_max, stop=stop_px, target=target_px, hold_days=5,
                reason=(f"隔夜20日累计{r.on:+.1%}、日内累计{r.id:+.1%}，隔夜弱/日内强，"
                        f"20日涨幅{r.ret20:+.1%}，σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
        return picks


STRATEGY = OvernightIntraday()
