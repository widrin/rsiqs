"""假设：
A股 T+1 意味着在日内买入的资金当天无法卖出，因此日内段（开盘→收盘）的持续上涨更可能反映真实资金的承接与信息消化，而非隔夜情绪；横截面上最近5日平均日内收益最高的成分股，未来一周的风险调整收益更高。
经济学理由：日内成交占全天绝大多数，收到的买卖力量与信息最多，日内强势说明有资金愿意承担隔夜风险建仓，是比隔夜跳空更可靠的买盘信号。
为什么没被套利掉：该信号需要把日收益拆成隔夜/日内两段并做5日横截面排序，机构量价因子以整体动量为主；散户也难系统化跟踪日内结构。
与现任策略差异：现任（ind_rs_adaptive3c_2611）用行业相对强度+20日动量/5日反转，本策略完全不看行业，只看日内承接结构，与隔夜跳空反转（gap_reversal_liquid_2612）方向相反，可作为独立 alpha 来源。
失效环境：高波动/Theme 驱动的暴涨段中，日内强势常伴随隔夜大幅跳空低开，收益被隔夜抹去；系统性下跌初期日内追高也易被套。
实现：过滤 ST、涨停、近20日日均额<1亿；按最近5日平均日内收益降序选前3只，加 20日涨幅非负的中期趋势过滤；σ自适应止损止盈，持有5日。单次 history、numpy 数组运算。
"""
import math

import numpy as np
import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class IntradayStrength:
    name = "intraday_strength_2612"
    min_rows = 40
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
            o = h["open"].to_numpy(dtype=float)
            c = h["close"].to_numpy(dtype=float)
            pc = h["prev_close"].to_numpy(dtype=float)
            amt = h["amount"].to_numpy(dtype=float)
            if o[-20:].min() <= 0 or c[-20:].min() <= 0 or pc[-1] <= 0:
                continue
            if not amt[-20:].mean() >= self.min_amount:
                continue
            close, prev = float(c[-1]), float(pc[-1])
            if not (math.isfinite(close) and math.isfinite(prev)):
                continue
            up, _ = limit_prices(code, name, prev, view.asof)
            if at_limit_up(close, up):
                continue
            intraday = c[-5:] / o[-5:] - 1.0
            id5 = float(intraday.mean())
            ret20 = float(c[-1] / c[-21] - 1.0)
            if not (math.isfinite(id5) and math.isfinite(ret20)):
                continue
            if ret20 < 0:
                continue
            rets = c[-20:] / c[-21:-1] - 1.0
            sigma = float(np.std(rets, ddof=1))
            if not (math.isfinite(sigma) and sigma > 0):
                continue
            rows.append((code, name, close, id5, ret20, sigma))
        if len(rows) < 30:
            return []
        df = pd.DataFrame(rows, columns=["code", "name", "close", "id5", "ret20", "sigma"])
        df = df.sort_values(["id5", "code"], ascending=[False, True]).head(self.top_n)
        picks = []
        for r in df.itertuples(index=False):
            sig = min(max(float(r.sigma), 0.01), 0.06)
            stop_px = round(r.close * (1 - 1.5 * sig), 2)
            target_px = round(r.close * (1 + 3.0 * sig), 2)
            entry_max = round(r.close * 1.025, 2)
            if not stop_px < entry_max < target_px:
                continue
            picks.append(Pick(
                code=r.code, name=r.name, score=float(r.id5),
                entry_max=entry_max, stop=stop_px, target=target_px, hold_days=5,
                reason=(f"近5日平均日内收益{r.id5:+.2%}（强承接），20日涨幅{r.ret20:+.1%}，"
                        f"σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
        return picks


STRATEGY = IntradayStrength()
