"""假设：
A股实行 T+1，盘前集合竞价与隔夜消息驱动的跳空（前收→次日开盘）无法在当日卖出，散户情绪容易在跳空中过度放大，而日内连续竞价才有真实成交验证。因此横截面上「最近3日累计隔夜跳空高」的股票，未来一周更可能回吐；反之累计隔夜跳空最低（甚至跳空为负但日内被承接）的股票风险调整收益更高。
经济学理由：隔夜段的信息含量低、交易量小、流动性薄，价格更容易被情绪与流动性冲击推动偏离；日内段才是信息被消化、成交量最大的时段，其价格更接近有效定价。
为什么没被套利掉：需要把日收益拆成隔夜/日内两段并做3日横截面排序，属低频量价结构信号，机构量价因子多关注整体动量/反转；T+1 使日内套利者无法当日回补，隔夜过度反应的套利成本高。
与现任策略差异：现任（ind_rs_adaptive3c_2611）用行业相对强度+个股20日动量/5日反转选股，本策略完全不看行业，只用隔夜跳空反转，与现任信号低相关。
失效环境：政策/主题驱动的连续涨停或重组行情中，隔夜强势会延续而非反转，反转策略在此时段跑输；系统性风险释放初期也会失效。
实现：过滤 ST、涨停、近20日日均额<1亿；按最近3日累计隔夜跳空的横截面排名升序选前3只；σ自适应止损止盈，持有5日。计算全部改为 numpy 数组，避免超时。
"""
import math

import numpy as np
import pandas as pd

from engine.dataview import DataView
from engine.rules import at_limit_up, is_st, limit_prices
from engine.types import Pick


class GapReversalLiquid:
    name = "gap_reversal_liquid_2612"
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
            if o[-20:].min() <= 0 or c[-20:].min() <= 0 or pc[-4:].min() <= 0:
                continue
            if not amt[-20:].mean() >= self.min_amount:
                continue
            close, prev = float(c[-1]), float(pc[-1])
            if not (math.isfinite(close) and math.isfinite(prev)):
                continue
            up, _ = limit_prices(code, name, prev, view.asof)
            if at_limit_up(close, up):
                continue
            gaps = o[-3:] / pc[-3:] - 1.0
            gap3 = float(gaps[0] + gaps[1] + gaps[2])
            ret20 = float(c[-1] / c[-21] - 1.0)
            rets = c[-20:] / c[-21:-1] - 1.0
            sigma = float(np.std(rets, ddof=1))
            if not (math.isfinite(gap3) and math.isfinite(ret20) and math.isfinite(sigma) and sigma > 0):
                continue
            rows.append((code, name, close, gap3, ret20, sigma))
        if len(rows) < 30:
            return []
        df = pd.DataFrame(rows, columns=["code", "name", "close", "gap3", "ret20", "sigma"])
        df = df.sort_values(["gap3", "code"], ascending=[True, True]).head(self.top_n)
        picks = []
        for r in df.itertuples(index=False):
            sig = min(max(float(r.sigma), 0.01), 0.06)
            stop_px = round(r.close * (1 - 1.5 * sig), 2)
            target_px = round(r.close * (1 + 3.0 * sig), 2)
            entry_max = round(r.close * 1.025, 2)
            if not stop_px < entry_max < target_px:
                continue
            picks.append(Pick(
                code=r.code, name=r.name, score=-float(r.gap3),
                entry_max=entry_max, stop=stop_px, target=target_px, hold_days=5,
                reason=(f"近3日累计隔夜跳空{r.gap3:+.1%}（低），20日涨幅{r.ret20:+.1%}，"
                        f"σ止损{stop_px:.2f}/止盈{target_px:.2f}，持有5日")))
        return picks


STRATEGY = GapReversalLiquid()
