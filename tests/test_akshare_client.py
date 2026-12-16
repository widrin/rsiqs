# tests/test_akshare_client.py
import json
from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

import data.akshare_client as akc
from data.akshare_client import AkClient, DataError, NoDataError, with_retry


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(akc.time, "sleep", lambda s: sleeps.append(s))
    return sleeps


def fake_ak(monkeypatch, **funcs):
    monkeypatch.setattr(akc, "ak", SimpleNamespace(**funcs))


def test_with_retry_succeeds_after_failures(no_sleep):
    calls = []

    def flaky(x, y=0):
        calls.append(x)
        if len(calls) < 3:
            raise ConnectionError("boom")
        return x + y

    assert with_retry(flaky, 1, y=2, attempts=3, wait=1.5) == 3
    assert len(calls) == 3
    assert len(no_sleep) == 2 and no_sleep[0] >= 1.5 and no_sleep[1] >= 3.0


def test_with_retry_reraises_last_error(no_sleep):
    n = []

    def bad():
        n.append(1)
        raise ValueError(f"fail {len(n)}")

    with pytest.raises(ValueError, match="fail 2"):
        with_retry(bad, attempts=2, wait=0)
    assert len(no_sleep) == 1


def test_trade_calendar(monkeypatch):
    df = pd.DataFrame({"trade_date": [date(2026, 1, 6), date(2026, 1, 5), date(2026, 1, 5)]})
    fake_ak(monkeypatch, tool_trade_date_hist_sina=lambda: df)
    assert AkClient().trade_calendar() == [date(2026, 1, 5), date(2026, 1, 6)]


def test_daily_bars_normalizes_chinese_columns(monkeypatch):
    seen = {}
    raw = pd.DataFrame({
        "日期": ["2026-01-06", "2026-01-05"], "股票代码": ["600000", "600000"],
        "开盘": [10.1, 10.0], "收盘": [10.3, 10.2], "最高": [10.5, 10.4],
        "最低": [10.0, 9.9], "成交量": [1200, 1000], "成交额": [1.2e6, 1.0e6],
        "振幅": [1.0, 1.0],
    })

    def hist(**kw):
        seen.update(kw)
        return raw

    fake_ak(monkeypatch, stock_zh_a_hist=hist)
    df = AkClient().daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))
    assert seen == {"symbol": "600000", "period": "daily", "start_date": "20260105",
                    "end_date": "20260106", "adjust": "qfq"}
    assert list(df.columns) == ["date", "open", "high", "low", "close", "volume", "amount"]
    assert df["date"].tolist() == [pd.Timestamp("2026-01-05"), pd.Timestamp("2026-01-06")]
    assert df["close"].tolist() == [10.2, 10.3]
    assert df["volume"].dtype == float


def test_daily_bars_falls_back_to_sina_and_converts_volume(monkeypatch):
    def em_fail(**kw):
        raise ConnectionError("push2 rate limited")

    raw = pd.DataFrame({
        "date": ["2026-01-06", "2026-01-05"], "open": [10.1, 10.0], "high": [10.5, 10.4],
        "low": [10.0, 9.9], "close": [10.3, 10.2], "volume": [120000, 100000],
        "amount": [1.2e6, 1.0e6], "outstanding_share": [1.0, 1.0], "turnover": [0.01, 0.01],
    })
    seen = {}

    def sina(**kw):
        seen.update(kw)
        return raw

    fake_ak(monkeypatch, stock_zh_a_hist=em_fail, stock_zh_a_daily=sina)
    df = AkClient().daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))
    assert seen == {"symbol": "sh600000", "start_date": "20260105", "end_date": "20260106", "adjust": "qfq"}
    assert list(df.columns) == ["date", "open", "high", "low", "close", "volume", "amount"]
    assert df["volume"].tolist() == [1000.0, 1200.0]  # 新浪单位为股，除以 100 拉齐成手


def test_daily_bars_classifies_sina_empty_shape_as_no_data(monkeypatch):
    def em_fail(**kw):
        raise ConnectionError("push2 rate limited")

    def sina_empty(**kw):
        raise ValueError("Length mismatch: Expected axis has 0 elements, new values have 2 elements")

    fake_ak(monkeypatch, stock_zh_a_hist=em_fail, stock_zh_a_daily=sina_empty)
    with pytest.raises(NoDataError, match="daily bars unavailable"):
        AkClient().daily_bars("689009", date(2026, 1, 5), date(2026, 1, 6))


def test_sina_symbol_prefix():
    assert akc._sina_symbol("600000") == "sh600000"
    assert akc._sina_symbol("000001") == "sz000001"
    assert akc._sina_symbol("300999") == "sz300999"
    assert akc._sina_symbol("920000") == "bj920000"


SINA_RAW = pd.DataFrame({
    "date": ["2026-01-06", "2026-01-05"], "open": [10.1, 10.0], "high": [10.5, 10.4],
    "low": [10.0, 9.9], "close": [10.3, 10.2], "volume": [120000, 100000],
    "amount": [1.2e6, 1.0e6], "outstanding_share": [1.0, 1.0], "turnover": [0.01, 0.01],
})


def test_em_min_interval_waits_between_requests(monkeypatch, no_sleep):
    raw = pd.DataFrame({
        "日期": ["2026-01-06"], "股票代码": ["600000"], "开盘": [10.1], "收盘": [10.3],
        "最高": [10.5], "最低": [10.0], "成交量": [1200], "成交额": [1.2e6], "振幅": [1.0]})
    fake_ak(monkeypatch, stock_zh_a_hist=lambda **kw: raw)
    c = AkClient(min_interval=1.0, jitter=0)
    c.daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))
    c.daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))
    assert len(no_sleep) == 1 and 0.9 < no_sleep[0] <= 1.0


def test_em_ban_is_persisted_and_shared_across_processes(monkeypatch, tmp_path, no_sleep):
    calls = []

    def em_fail(**kw):
        calls.append(1)
        raise ConnectionError("rate limited")

    fake_ak(monkeypatch, stock_zh_a_hist=em_fail, stock_zh_a_daily=lambda **kw: SINA_RAW)
    ban = tmp_path / "em_cooldown.json"
    AkClient(wait=0, ban_path=ban).daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))
    assert len(calls) == 1
    state = json.loads(ban.read_text(encoding="utf-8"))
    assert state["fails"] >= akc.EM_FAIL_LIMIT and state["until"] > akc.time.time()

    AkClient(wait=0, ban_path=ban).daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))
    assert len(calls) == 1  # 另一个进程从文件读到冷却期，也不再打东财


def test_em_success_clears_persisted_failure_count(monkeypatch, tmp_path, no_sleep):
    ban = tmp_path / "em_cooldown.json"
    ban.write_text(json.dumps({"until": 0.0, "fails": 9}), encoding="utf-8")
    fake_ak(monkeypatch, stock_zh_a_hist=lambda **kw: pd.DataFrame({
        "日期": ["2026-01-06"], "股票代码": ["600000"], "开盘": [10.1], "收盘": [10.3],
        "最高": [10.5], "最低": [10.0], "成交量": [1200], "成交额": [1.2e6], "振幅": [1.0]}))
    AkClient(wait=0, ban_path=ban).daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))
    state = json.loads(ban.read_text(encoding="utf-8"))
    assert state["until"] == 0.0 and state["fails"] == 0
    assert state["bans"] == 0 and state["notified_until"] == 0.0  # 成功同时清零累计熔断次数与已通知标记


def test_daily_bars_breaker_skips_em_until_cooldown_ends(monkeypatch, no_sleep):
    calls = []

    def em_fail(**kw):
        calls.append(1)
        raise ConnectionError("rate limited")

    fake_ak(monkeypatch, stock_zh_a_hist=em_fail,
            stock_zh_a_daily=lambda **kw: SINA_RAW)
    c = AkClient(wait=0)
    c.daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))  # with_retry 3 次全失败即触发熔断
    assert len(calls) == 1 and c._em_skip_until > akc.time.time()
    c.daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))  # 冷却期内：不再打东财
    assert len(calls) == 1

    c._em_skip_until = 0.0  # 模拟冷却结束，东财已恢复
    fake_ak(monkeypatch, stock_zh_a_hist=lambda **kw: pd.DataFrame({
        "日期": ["2026-01-06"], "股票代码": ["600000"], "开盘": [10.1], "收盘": [10.3],
        "最高": [10.5], "最低": [10.0], "成交量": [1200], "成交额": [1.2e6], "振幅": [1.0]}),
        stock_zh_a_daily=lambda **kw: pytest.fail("should use EM again"))
    c.daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))
    assert c._em_fail_streak == 0  # 一次成功即清零计数


def test_em_cooldown_doubles_each_ban_and_notifies_after_a_day(monkeypatch, no_sleep):
    """连续熔断的冷却按 30 分钟、1 小时、2 小时……翻倍，直到一次成功才清零；冷却超过 1 天时推送一次告警。"""
    now = [1000.0]
    monkeypatch.setattr(akc.time, "time", lambda: now[0])

    def em_fail(**kw):
        raise ConnectionError("rate limited")

    fake_ak(monkeypatch, stock_zh_a_hist=em_fail, stock_zh_a_daily=lambda **kw: SINA_RAW)
    c = AkClient(wait=0)
    sent = []
    c.notifier = SimpleNamespace(send_text=lambda text: sent.append(text) or True)

    cooldowns = []
    for _ in range(7):
        c._em_fail_streak = 0
        c._em_skip_until = now[0] - 1  # 冷却刚结束就重试、东财仍被限流：算同一波，继续翻倍
        c.daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))
        cooldowns.append(c._em_skip_until - now[0])

    assert cooldowns == [1800.0 * 2 ** i for i in range(7)]  # 30 分钟 → 32 小时
    assert len(sent) == 1  # 只有第 7 次（32 小时）超过 1 天才推送
    assert "第 7 次" in sent[0]

    fake_ak(monkeypatch, stock_zh_a_hist=lambda **kw: pd.DataFrame({
        "日期": ["2026-01-06"], "股票代码": ["600000"], "开盘": [10.1], "收盘": [10.3],
        "最高": [10.5], "最低": [10.0], "成交量": [1200], "成交额": [1.2e6], "振幅": [1.0]}))
    c._em_skip_until = 0.0
    c.daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))
    assert c._em_ban_count == 0  # 恢复后累计熔断次数清零，下次再从 30 分钟起算


def test_em_ban_count_resets_after_a_long_idle_gap(monkeypatch, no_sleep):
    """冷却结束很久之后（如收盘到次日）才再次失败：视为新一轮，从 30 分钟起算，不继承跨夜残留。"""
    now = [100000.0]
    monkeypatch.setattr(akc.time, "time", lambda: now[0])

    def em_fail(**kw):
        raise ConnectionError("rate limited")

    fake_ak(monkeypatch, stock_zh_a_hist=em_fail, stock_zh_a_daily=lambda **kw: SINA_RAW)
    c = AkClient(wait=0)
    c._em_fail_streak = 12
    c._em_ban_count = 5
    c._em_skip_until = now[0] - 7200  # 上一轮冷却 2 小时前就结束了，之后没有任何请求
    c.daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))
    assert c._em_ban_count == 1  # 不继承 5，重新从第一次熔断算
    assert c._em_skip_until - now[0] == akc.EM_COOLDOWN_BASE  # 冷却回到 30 分钟


def test_raw_bars_unadjusted_with_reference_prev_close(monkeypatch):
    seen = {}
    raw = pd.DataFrame({  # 1 月 6 日 10 转 5：除权参考价 10.40 / 1.5 = 6.93，当天收 7.00，涨跌额 0.07
        "日期": ["2026-01-06", "2026-01-05"], "开盘": [6.95, 10.1], "收盘": [7.0, 10.4], "最高": [7.1, 10.5],
        "最低": [6.9, 10.0], "成交量": [1500, 1000], "成交额": [1.05e6, 1.04e6], "涨跌幅": [1.01, 1.96],
        "涨跌额": [0.07, 0.2]})

    def hist(**kw):
        seen.update(kw)
        return raw

    fake_ak(monkeypatch, stock_zh_a_hist=hist)
    df = AkClient().raw_bars("600000", date(2026, 1, 5), date(2026, 1, 6))
    assert seen["adjust"] == ""
    assert list(df.columns) == ["date", "open", "high", "low", "close", "volume", "amount", "prev_close"]
    assert df["prev_close"].tolist() == [10.2, 6.93]  # 收盘 - 涨跌额：交易所当天的参考昨收
    # 高价股：昨收 1500.00，收 1523.45，涨跌幅只有两位小数（1.56%），按它反推会得到 1500.05
    raw2 = raw.iloc[:1].assign(收盘=1523.45, 最高=1530.0, 最低=1500.0, 开盘=1505.0, 涨跌幅=1.56, 涨跌额=23.45)
    fake_ak(monkeypatch, stock_zh_a_hist=lambda **kw: raw2)
    assert AkClient().raw_bars("600519", date(2026, 1, 6), date(2026, 1, 6))["prev_close"].tolist() == [1500.0]


def test_raw_bars_falls_back_to_sina_with_shifted_prev_close(monkeypatch, no_sleep):
    def em_fail(**kw):
        raise ConnectionError("rate limited")

    raw = pd.DataFrame({  # 新浪默认不复权；7 日是除权日，推算的参考昨收（10.30）会偏高——东财恢复后增量修正
        "date": ["2026-01-05", "2026-01-06", "2026-01-07"], "open": [10.0, 10.1, 6.95],
        "high": [10.4, 10.5, 7.1], "low": [9.9, 10.0, 6.9], "close": [10.2, 10.3, 7.0],
        "volume": [100000, 120000, 150000], "amount": [1.0e6, 1.2e6, 1.05e6],
        "outstanding_share": [1.0, 1.0, 1.0], "turnover": [0.01, 0.01, 0.01]})
    seen = {}

    def sina(**kw):
        seen.update(kw)
        return raw

    fake_ak(monkeypatch, stock_zh_a_hist=em_fail, stock_zh_a_daily=sina)
    df = AkClient(wait=0).raw_bars("600000", date(2026, 1, 6), date(2026, 1, 7))
    assert seen["start_date"] == "20251230"  # 向前多取 RAW_PREV_BUFFER 个自然日，保证有前一根收盘
    assert list(df.columns) == ["date", "open", "high", "low", "close", "volume", "amount", "prev_close"]
    assert df["date"].tolist() == [pd.Timestamp("2026-01-06"), pd.Timestamp("2026-01-07")]  # 缓冲行已裁掉
    assert df["prev_close"].tolist() == [10.2, 10.3]  # 前一根收盘
    assert df["volume"].tolist() == [1200.0, 1500.0]  # 股 -> 手


def test_daily_bars_empty_and_bad_columns(monkeypatch):
    fake_ak(monkeypatch, stock_zh_a_hist=lambda **kw: pd.DataFrame())
    empty = AkClient().daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))
    assert empty.empty and "close" in empty.columns

    fake_ak(monkeypatch, stock_zh_a_hist=lambda **kw: pd.DataFrame({"日期": ["2026-01-05"]}))
    with pytest.raises(DataError, match="收盘"):
        AkClient().daily_bars("600000", date(2026, 1, 5), date(2026, 1, 6))


def test_index_daily(monkeypatch):
    raw = pd.DataFrame({"date": ["2026-01-06", "2026-01-05"], "open": [1, 1],
                        "high": [1, 1], "low": [1, 1], "close": [4010.5, 4000.0], "volume": [1, 1]})
    fake_ak(monkeypatch, stock_zh_index_daily=lambda symbol: raw)
    s = AkClient().index_daily()
    assert s.index.tolist() == [pd.Timestamp("2026-01-05"), pd.Timestamp("2026-01-06")]
    assert s.tolist() == [4000.0, 4010.5]
    assert s.name == "sh000300"


def test_dividends_keeps_implemented_events_per_share(monkeypatch):
    seen = {}

    def detail(symbol, indicator):
        seen.update(symbol=symbol, indicator=indicator)
        return pd.DataFrame({  # 新浪原表：每 10 股送股、转增（股）、派息（税前，元）
            "公告日期": [date(2026, 6, 1), date(2025, 6, 1), date(2024, 6, 1), date(2023, 6, 1)],
            "送股": [0.0, 3.0, float("nan"), 0.0], "转增": [5.0, 0.0, 0.0, 0.0],
            "派息": [3.0, 1.5, 2.0, 0.0], "进度": ["实施", "实施", "预案", "实施"],
            "除权除息日": [date(2026, 6, 20), date(2025, 6, 20), date(2024, 6, 20), date(2023, 6, 20)],
            "股权登记日": [None] * 4, "红股上市日": [None] * 4})

    fake_ak(monkeypatch, stock_history_dividend_detail=detail)
    df = AkClient().dividends("600000")
    assert seen == {"symbol": "600000", "indicator": "分红"}
    assert list(df.columns) == ["ex_date", "cash", "ratio"]
    # 按除权日升序；未实施的预案和全为 0 的"不分配"剔除；换算成每股
    assert df.to_dict("records") == [{"ex_date": date(2025, 6, 20), "cash": 0.15, "ratio": 0.3},
                                     {"ex_date": date(2026, 6, 20), "cash": 0.3, "ratio": 0.5}]


def test_dividends_empty_and_bad_columns(monkeypatch):
    fake_ak(monkeypatch, stock_history_dividend_detail=lambda symbol, indicator: pd.DataFrame())
    assert AkClient().dividends("600000").empty
    fake_ak(monkeypatch, stock_history_dividend_detail=lambda symbol, indicator: pd.DataFrame({"派息": [1.0]}))
    with pytest.raises(DataError):
        AkClient().dividends("600000")


def test_universe_unions_csi300_and_csi500(monkeypatch):
    cons = {"000300": pd.DataFrame({"成分券代码": ["600000", "1"]}),
            "000905": pd.DataFrame({"成分券代码": ["600000", "300750"]})}
    fake_ak(monkeypatch, index_stock_cons_csindex=lambda symbol: cons[symbol])
    assert AkClient().universe() == ["000001", "300750", "600000"]


EM_SPOT = pd.DataFrame({
    "序号": [1, 2], "代码": ["600000", "300750"], "名称": ["浦发银行", "宁德时代"],
    "最新价": [10.5, 200.0], "涨跌幅": [2.0, -1.0], "成交量": [1000, 2000],
    "成交额": [1.0e6, 4.0e7], "最高": [10.6, 203.0], "今开": [10.2, 201.0], "昨收": [10.3, 202.0],
})
SINA_SPOT = pd.DataFrame({
    "代码": ["sh600000", "sz300750"], "名称": ["浦发银行", "宁德时代"], "最新价": [10.5, 200.0],
    "涨跌额": [0.2, -2.0], "涨跌幅": [2.0, -1.0], "昨收": [10.3, 202.0], "今开": [10.2, 201.0],
    "最高": [10.6, 203.0], "最低": [10.1, 199.0], "成交量": [100000, 200000], "成交额": [1.0e6, 4.0e7],
})
SPOT_COLS = ["code", "name", "open", "prev_close", "last", "pct", "volume", "amount", "high"]


def test_spot_em(monkeypatch):
    fake_ak(monkeypatch, stock_zh_a_spot_em=lambda: EM_SPOT,
            stock_zh_a_spot=lambda: pytest.fail("fallback should not be called"))
    df = AkClient().spot()
    assert list(df.columns) == SPOT_COLS
    row = df.set_index("code").loc["300750"]
    assert (row["open"], row["prev_close"], row["last"], row["high"]) == (201.0, 202.0, 200.0, 203.0)


def test_spot_falls_back_to_sina_when_em_raises(monkeypatch):
    def em():
        raise ConnectionError("em down")

    fake_ak(monkeypatch, stock_zh_a_spot_em=em, stock_zh_a_spot=lambda: SINA_SPOT)
    df = AkClient().spot()
    assert list(df.columns) == SPOT_COLS
    assert df["code"].tolist() == ["600000", "300750"]
    assert df["volume"].tolist() == [1000.0, 2000.0]  # 股 -> 手


def test_spot_both_fail_raises_data_error(monkeypatch):
    def down():
        raise ConnectionError("down")

    fake_ak(monkeypatch, stock_zh_a_spot_em=down, stock_zh_a_spot=down)
    with pytest.raises(DataError):
        AkClient().spot()


def test_news_global(monkeypatch):
    raw = pd.DataFrame({"标题": ["a", "b", "c"], "内容": ["ca", "cb", "cc"],
                        "发布日期": ["2026-10-15"] * 3, "发布时间": ["09:00:00", "09:01:00", "09:02:00"]})
    fake_ak(monkeypatch, stock_info_global_cls=lambda symbol: raw)
    items = AkClient().news_global(limit=2)  # 接口按时间升序返回：取最新的两条，最新的在前
    assert items == [{"title": "c", "content": "cc", "time": "2026-10-15 09:02:00"},
                     {"title": "b", "content": "cb", "time": "2026-10-15 09:01:00"}]


def test_stock_news(monkeypatch):
    raw = pd.DataFrame({"关键词": ["600000"] * 2, "新闻标题": ["t2", "t1"], "新闻内容": ["c2", "c1"],
                        "发布时间": ["2026-10-14 08:00:00", "2026-10-15 08:00:00"],
                        "文章来源": ["x", "y"], "新闻链接": ["u1", "u2"]})
    fake_ak(monkeypatch, stock_news_em=lambda symbol: raw)
    assert AkClient().stock_news("600000", limit=1) == [
        {"title": "t1", "content": "c1", "time": "2026-10-15 08:00:00"}]


def test_notices(monkeypatch):
    seen = {}
    raw = pd.DataFrame({"代码": [600], "名称": ["浦发银行"], "公告标题": ["年报"],
                        "公告类型": ["定期报告"], "公告日期": ["2026-10-15"], "网址": ["u"]})

    def report(symbol, date):
        seen.update(symbol=symbol, date=date)
        return raw

    fake_ak(monkeypatch, stock_notice_report=report)
    df = AkClient().notices(date(2026, 10, 15))
    assert seen == {"symbol": "全部", "date": "20261015"}
    assert list(df.columns) == ["code", "name", "title", "type"]
    assert df.iloc[0].tolist() == ["000600", "浦发银行", "年报", "定期报告"]


def test_zt_pool(monkeypatch):
    seen = {}
    raw = pd.DataFrame({"序号": [1], "代码": [600000], "名称": ["浦发银行"], "涨跌幅": [10.01],
                        "最新价": [10.5], "成交额": [3.2e8], "流通市值": [1e10], "总市值": [1e10],
                        "换手率": [1.2], "封板资金": [8.8e7], "首次封板时间": ["092530"],
                        "最后封板时间": ["145500"], "炸板次数": [2], "涨停统计": ["3/2"],
                        "连板数": [2], "所属行业": ["银行"]})

    def pool(date):
        seen["date"] = date
        return raw

    fake_ak(monkeypatch, stock_zt_pool_em=pool)
    df = AkClient().zt_pool(date(2026, 10, 15))
    assert seen == {"date": "20261015"}
    assert df.iloc[0].to_dict() == {"code": "600000", "name": "浦发银行", "pct": 10.01, "close": 10.5,
                                    "amount": 3.2e8, "turnover": 1.2, "seal_amount": 8.8e7,
                                    "first_seal": "092530", "last_seal": "145500",
                                    "open_times": 2.0, "boards": 2.0, "industry": "银行"}


def test_zt_pool_empty_day_returns_typed_empty(monkeypatch):
    def pool(date):
        raise KeyError("没有数据")

    fake_ak(monkeypatch, stock_zt_pool_em=pool)
    df = AkClient().zt_pool(date(2026, 10, 18))
    assert df.empty and "code" in df.columns and "boards" in df.columns


def test_empty_results_raising_key_error_are_empty(monkeypatch):
    def no_rows(**kw):  # akshare 在没有结果时对空表取列，抛 KeyError
        raise KeyError("代码")

    fake_ak(monkeypatch, stock_notice_report=no_rows, stock_news_em=no_rows)
    assert AkClient().notices(date(2026, 10, 1)).empty
    assert AkClient().stock_news("600000") == []


def test_spot_em_retries_before_falling_back(monkeypatch, no_sleep):
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("em blip")
        return EM_SPOT

    fake_ak(monkeypatch, stock_zh_a_spot_em=flaky, stock_zh_a_spot=lambda: pytest.fail("no fallback"))
    assert len(AkClient().spot()) == 2 and len(calls) == 2


BID_ASK = {"今开": 10.2, "昨收": 10.0, "最新": 10.3, "最高": 10.4, "总手": 1200.0, "金额": 1.2e6, "涨幅": 3.0}


def _bid_ask(values):
    return pd.DataFrame({"item": list(values), "value": list(values.values())})


def test_spot_for_codes_uses_per_stock_quotes(monkeypatch):
    seen = []

    def quote(symbol):
        seen.append(symbol)
        if symbol == "000002":
            raise ConnectionError("down")
        return _bid_ask({**BID_ASK, "今开": "-"} if symbol == "000003" else BID_ASK)

    def tencent_skip(*args, **kwargs):
        raise ConnectionError("腾讯不可用")

    monkeypatch.setattr(akc.requests, "get", tencent_skip)
    fake_ak(monkeypatch, stock_bid_ask_em=quote, stock_zh_a_spot_em=lambda: pytest.fail("no full-market spot"))
    df = AkClient(wait=0).spot(["600000", "000003"])  # 无失败代码：全部取到
    assert list(df.columns) == SPOT_COLS
    assert df["code"].tolist() == ["600000", "000003"]
    r = df.set_index("code").loc["600000"]
    assert (r["open"], r["prev_close"], r["last"], r["high"], r["volume"], r["pct"]) == (10.2, 10.0, 10.3, 10.4, 1200.0, 3.0)
    assert pd.isna(df.set_index("code").loc["000003", "open"])  # 停牌时报价为 "-"
    assert AkClient().spot([]).empty and list(AkClient().spot([]).columns) == SPOT_COLS

    # 另：一只失败会触发东财熔断（3 次重试 = EM_FAIL_LIMIT），后续代码被跳过，腾讯也挂时只剩成功的那只
    df2 = AkClient(wait=0).spot(["600000", "000002", "000003"])
    assert df2["code"].tolist() == ["600000"]  # 000002 失败后熔断，000003 被跳，腾讯挂无兜底


def test_spot_for_codes_falls_back_to_sina_snapshot(monkeypatch):
    def down(symbol):
        raise ConnectionError("东财限流")

    def tencent_down(*args, **kwargs):
        raise ConnectionError("腾讯不可用")

    monkeypatch.setattr(akc.requests, "get", tencent_down)
    fake_ak(monkeypatch, stock_bid_ask_em=down,
            stock_zh_a_spot_em=lambda: pytest.fail("回退不应再打东财"),
            stock_zh_a_spot=lambda: SINA_SPOT)
    df = AkClient(wait=0).spot(["600000", "300750"], fallback=True)
    assert set(df["code"]) == {"600000", "300750"}
    r = df.set_index("code").loc["600000"]
    assert (r["prev_close"], r["last"], r["high"]) == (10.3, 10.5, 10.6)


def test_spot_for_codes_fallback_fills_only_missing(monkeypatch):
    def quote(symbol):
        if symbol == "600000":
            return _bid_ask(BID_ASK)
        raise ConnectionError("down")

    def tencent_down(*args, **kwargs):
        raise ConnectionError("腾讯不可用")

    monkeypatch.setattr(akc.requests, "get", tencent_down)
    fake_ak(monkeypatch, stock_bid_ask_em=quote,
            stock_zh_a_spot_em=lambda: pytest.fail("回退不应再打东财"),
            stock_zh_a_spot=lambda: SINA_SPOT)
    df = AkClient(wait=0).spot(["600000", "300750"], fallback=True).set_index("code")
    assert df.loc["600000", "last"] == 10.3 and df.loc["600000", "name"] == ""  # 个股报价没有名称
    assert df.loc["300750", "name"] == "宁德时代"                              # 缺的这只由快照补上


def test_spot_for_codes_without_fallback_still_raises(monkeypatch):
    def down(symbol):
        raise ConnectionError("down")

    def tencent_down(*args, **kwargs):
        raise ConnectionError("腾讯不可用")

    monkeypatch.setattr(akc.requests, "get", tencent_down)
    fake_ak(monkeypatch, stock_bid_ask_em=down,
            stock_zh_a_spot_em=lambda: pytest.fail("未开启 fallback 时不应取全市场快照"))
    with pytest.raises(DataError, match="个股报价全部获取失败"):
        AkClient(wait=0).spot(["600000"])


def test_spot_for_codes_raises_when_snapshot_also_fails(monkeypatch):
    def down(*args, **kwargs):
        raise ConnectionError("down")

    monkeypatch.setattr(akc.requests, "get", down)
    fake_ak(monkeypatch, stock_bid_ask_em=down, stock_zh_a_spot_em=down, stock_zh_a_spot=down)
    with pytest.raises(DataError, match="东财/腾讯/新浪"):
        AkClient(wait=0).spot(["600000"], fallback=True)


class FakeResp:
    def __init__(self, text):
        self.text = text
        self.encoding = "utf-8"

    def raise_for_status(self):
        pass


def _tencent_line(code, name, last, prev, open_, high, pct, volume, amount_wan):
    fields = [""] * 88
    fields[0], fields[1], fields[2] = "1", name, code
    fields[3], fields[4], fields[5], fields[6] = str(last), str(prev), str(open_), str(volume)
    fields[32], fields[33], fields[37] = str(pct), str(high), str(amount_wan)
    prefix = "sh" if code.startswith("6") else "sz"
    return f'v_{prefix}{code}="' + "~".join(fields) + '";'


def test_spot_for_codes_uses_tencent_before_full_market_snapshot(monkeypatch):
    def down(symbol):
        raise ConnectionError("东财限流")

    text = (_tencent_line("600000", "浦发银行", 10.09, 10.09, 10.05, 10.23, 0.0, 824086, 83502)
            + _tencent_line("300750", "宁德时代", 200.0, 202.0, 201.0, 203.0, -1.0, 2000, 40000))
    seen = {}

    def get(url, **kwargs):
        seen["url"] = url
        return FakeResp(text)

    monkeypatch.setattr(akc.requests, "get", get)
    fake_ak(monkeypatch, stock_bid_ask_em=down,
            stock_zh_a_spot_em=lambda: pytest.fail("腾讯已有报价，不该再取东财快照"),
            stock_zh_a_spot=lambda: pytest.fail("腾讯已有报价，不该再取新浪快照"))
    df = AkClient(wait=0).spot(["600000", "300750"], fallback=True).set_index("code")
    assert seen["url"].startswith(akc.TENCENT_URL) and "sh600000" in seen["url"]
    r = df.loc["600000"]
    assert (r["open"], r["prev_close"], r["last"], r["high"]) == (10.05, 10.09, 10.09, 10.23)
    assert r["volume"] == 824086.0
    assert r["amount"] == 83502 * 10000  # 腾讯成交额单位为万元
    assert df.loc["300750", "name"] == "宁德时代" and df.loc["300750", "pct"] == -1.0


def test_tencent_rows_batches_by_60_and_skips_empty(monkeypatch):
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        return FakeResp('v_pv_none_match="1";')

    monkeypatch.setattr(akc.requests, "get", get)
    out = AkClient()._tencent_rows([f"{600000 + i:06d}" for i in range(61)])
    assert len(calls) == 2
    assert out.empty and list(out.columns) == SPOT_COLS


def test_spot_for_codes_skips_em_during_cooldown(monkeypatch):
    calls = []

    def quote(symbol):
        calls.append(symbol)
        return _bid_ask(BID_ASK)

    text = _tencent_line("600000", "浦发银行", 10.09, 10.09, 10.05, 10.23, 0.0, 824086, 83502)
    monkeypatch.setattr(akc.requests, "get", lambda url, **kw: FakeResp(text))
    fake_ak(monkeypatch, stock_bid_ask_em=quote,
            stock_zh_a_spot_em=lambda: pytest.fail("熔断冷却中不该再打东财快照"),
            stock_zh_a_spot=lambda: pytest.fail("腾讯已补齐报价"))
    c = AkClient(wait=0)
    c._em_skip_until = akc.time.time() + 60  # 模拟连续失败后进入冷却期
    df = c.spot(["600000"], fallback=True)
    assert calls == [] and df.iloc[0]["last"] == 10.09


def test_spot_full_market_skips_em_during_cooldown(monkeypatch):
    fake_ak(monkeypatch, stock_zh_a_spot_em=lambda: pytest.fail("熔断冷却中不该再打东财"),
            stock_zh_a_spot=lambda: SINA_SPOT)
    c = AkClient(wait=0)
    c._em_skip_until = akc.time.time() + 60
    df = c.spot()
    assert list(df["code"]) == ["600000", "300750"]


def test_names_from_exchange_lists(monkeypatch):
    sh = {"主板A股": pd.DataFrame({"证券代码": ["600000"], "证券简称": ["浦发银行"]}),
          "科创板": pd.DataFrame({"证券代码": ["688001"], "证券简称": ["华兴源创"]})}
    fake_ak(monkeypatch, stock_info_sh_name_code=lambda symbol: sh[symbol],
            stock_info_sz_name_code=lambda symbol: pd.DataFrame({"A股代码": [1], "A股简称": ["*ST平安"]}))
    assert AkClient().names() == {"600000": "浦发银行", "688001": "华兴源创", "000001": "*ST平安"}


def test_names_partial_when_one_exchange_fails(monkeypatch):
    def sz_down(symbol):
        raise ConnectionError("szse down")

    fake_ak(monkeypatch, stock_info_sh_name_code=lambda symbol: pd.DataFrame({"证券代码": ["600000"], "证券简称": ["浦发银行"]}),
            stock_info_sz_name_code=sz_down)
    assert AkClient(wait=0).names() == {"600000": "浦发银行"}
    fake_ak(monkeypatch, stock_info_sh_name_code=sz_down, stock_info_sz_name_code=sz_down)
    with pytest.raises(DataError):
        AkClient(wait=0).names()


def test_index_daily_falls_back_to_eastmoney(monkeypatch):
    def sina(symbol):
        raise ConnectionError("sina down")

    seen = {}

    def em(symbol, start_date="19900101", end_date="20500101"):
        seen["symbol"] = symbol
        return pd.DataFrame({"date": ["2026-01-05", "2026-01-06"], "open": [1, 1], "close": [4000.0, 4010.5],
                             "high": [1, 1], "low": [1, 1], "volume": [1, 1], "amount": [1, 1]})

    fake_ak(monkeypatch, stock_zh_index_daily=sina, stock_zh_index_daily_em=em)
    s = AkClient(wait=0).index_daily("sh000300")
    assert seen == {"symbol": "sh000300"} and s.tolist() == [4000.0, 4010.5] and s.name == "sh000300"


def test_index_daily_picks_most_recent_source(monkeypatch):
    """新浪不报错但只到 11-06，东财已到 11-09：选东财（这是 2026-11-09 settle_data 失败的根因）。"""
    def sina(symbol):  # 新浪静默缺最后一天，旧代码的 try/except 不会进 fallback
        return pd.DataFrame({"date": ["2026-11-05", "2026-11-06"], "open": [1, 1], "close": [3980.0, 4000.0],
                             "high": [1, 1], "low": [1, 1], "volume": [1, 1], "amount": [1, 1]})

    def em(symbol, start_date="19900101", end_date="20500101"):
        return pd.DataFrame({"date": ["2026-11-06", "2026-11-09"], "open": [1, 1], "close": [4000.0, 4025.5],
                             "high": [1, 1], "low": [1, 1], "volume": [1, 1], "amount": [1, 1]})

    fake_ak(monkeypatch, stock_zh_index_daily=sina, stock_zh_index_daily_em=em)
    s = AkClient(wait=0).index_daily("sh000300")
    # 选东财的那份，日期覆盖到 11-09
    assert list(s.index) == [pd.Timestamp("2026-11-06"), pd.Timestamp("2026-11-09")]
    assert s.tolist() == [4000.0, 4025.5]

    # 反过来：新浪数据更新，东财滞后时选新浪
    def sina_fresh(symbol):
        return pd.DataFrame({"date": ["2026-11-06", "2026-11-09"], "open": [1, 1], "close": [4000.0, 4025.5],
                             "high": [1, 1], "low": [1, 1], "volume": [1, 1], "amount": [1, 1]})

    def em_stale(symbol, start_date="19900101", end_date="20500101"):
        return pd.DataFrame({"date": ["2026-11-05", "2026-11-06"], "open": [1, 1], "close": [3980.0, 4000.0],
                             "high": [1, 1], "low": [1, 1], "volume": [1, 1], "amount": [1, 1]})

    fake_ak(monkeypatch, stock_zh_index_daily=sina_fresh, stock_zh_index_daily_em=em_stale)
    s = AkClient(wait=0).index_daily("sh000300")
    assert list(s.index) == [pd.Timestamp("2026-11-06"), pd.Timestamp("2026-11-09")]


def test_index_daily_falls_back_to_tencent(monkeypatch):
    """新浪缺当日 + 东财熔断中：选腾讯（2026-11-12 东财限流叠加新浪延迟、settle_data 重试 5 次全失败的兜底）。"""
    def sina(symbol):
        return pd.DataFrame({"date": ["2026-11-10", "2026-11-11"], "open": [1, 1], "close": [4000.0, 4010.5],
                             "high": [1, 1], "low": [1, 1], "volume": [1, 1], "amount": [1, 1]})

    def tx(symbol):
        return pd.DataFrame({"date": ["2026-11-11", "2026-11-12"], "open": [1, 1], "close": [4010.5, 4043.93],
                             "high": [1, 1], "low": [1, 1], "amount": [1, 1]})

    def em(symbol, start_date="19900101", end_date="20500101"):
        raise AssertionError("熔断冷却中不应请求东财")

    fake_ak(monkeypatch, stock_zh_index_daily=sina, stock_zh_index_daily_tx=tx, stock_zh_index_daily_em=em)
    client = AkClient(wait=0)
    client._em_skip_until = 10**12  # 熔断冷却中
    s = client.index_daily("sh000300")
    assert list(s.index) == [pd.Timestamp("2026-11-11"), pd.Timestamp("2026-11-12")]
    assert s.tolist() == [4010.5, 4043.93] and s.name == "sh000300"


def test_index_daily_tencent_failure_still_raises(monkeypatch):
    """三源都失败时仍抛 DataError：新浪延迟 + 东财熔断 + 腾讯挂了不静默返回旧数据。"""
    def down(symbol):
        raise ConnectionError("down")

    def em(symbol, start_date="19900101", end_date="20500101"):
        raise ConnectionError("rate limited")

    fake_ak(monkeypatch, stock_zh_index_daily=down, stock_zh_index_daily_tx=down,
            stock_zh_index_daily_em=em)
    with pytest.raises(DataError, match="均失败"):
        AkClient(wait=0).index_daily("sh000300")


def test_client_sets_a_default_socket_timeout():
    import socket
    old = socket.getdefaulttimeout()
    try:
        socket.setdefaulttimeout(None)
        AkClient()
        assert socket.getdefaulttimeout() == akc.SOCKET_TIMEOUT
    finally:
        socket.setdefaulttimeout(old)


def test_spot_for_codes_all_failing_raises(monkeypatch):
    def down(symbol):
        raise ConnectionError("push2 down")

    def tencent_down(*args, **kwargs):
        raise ConnectionError("tencent down")

    monkeypatch.setattr(akc.requests, "get", tencent_down)
    fake_ak(monkeypatch, stock_bid_ask_em=down)
    with pytest.raises(DataError):  # 一只都取不到：让盘中监控计入失败并告警，而不是当成全部停牌
        AkClient(wait=0).spot(["600000", "000001"])


def test_spot_for_codes_renamed_field_raises(monkeypatch):
    renamed = {("开盘价" if k == "今开" else k): v for k, v in BID_ASK.items()}
    fake_ak(monkeypatch, stock_bid_ask_em=lambda symbol: _bid_ask(renamed))
    with pytest.raises(DataError, match="今开"):  # 不能静默变成 NaN
        AkClient().spot(["600000"])


def test_spot_for_codes_streams_rows_into_sink(monkeypatch):
    fake_ak(monkeypatch, stock_bid_ask_em=lambda symbol: _bid_ask(BID_ASK))
    rows = []
    AkClient().spot(["600000", "000001"], sink=rows)
    assert [r["code"] for r in rows] == ["600000", "000001"] and rows[0]["open"] == 10.2


def test_industry_map_maps_sw_codes_to_l1_names(monkeypatch):
    sw = pd.DataFrame({  # 000001 有两条历史，取 start_date 最新的（480301=银行）
        "symbol": ["000001", "000001", "600519", "300750"],
        "start_date": [date(2014, 2, 21), date(2021, 7, 30), date(2021, 7, 30), date(2021, 7, 30)],
        "industry_code": ["480101", "480301", "340501", "630701"],
        "update_time": [date(2015, 10, 27), date(2025, 12, 15), date(2022, 5, 9), date(2025, 10, 15)],
    })
    cn = pd.DataFrame({  # 只列分级=1 的行（一级行业代码→名称）
        "类目编码": ["S48", "S34", "S63"], "类目名称": ["银行", "食品饮料", "电力设备"],
        "分级": [1, 1, 1],
    })
    fake_ak(monkeypatch, stock_industry_clf_hist_sw=lambda: sw,
            stock_industry_category_cninfo=lambda symbol: cn)
    out = AkClient().industry_map()
    assert out == {"000001": "银行", "600519": "食品饮料", "300750": "电力设备"}


def test_industry_map_falls_unknown_codes_to_other(monkeypatch):
    sw = pd.DataFrame({"symbol": ["999999"], "start_date": [date(2021, 7, 30)],
                       "industry_code": ["999999"], "update_time": [date(2021, 7, 31)]})
    cn = pd.DataFrame({"类目编码": ["S48"], "类目名称": ["银行"], "分级": [1]})
    fake_ak(monkeypatch, stock_industry_clf_hist_sw=lambda: sw,
            stock_industry_category_cninfo=lambda symbol: cn)
    assert AkClient().industry_map() == {"999999": "其他"}


def test_industry_map_raises_on_empty_sources(monkeypatch):
    fake_ak(monkeypatch, stock_industry_clf_hist_sw=lambda: pd.DataFrame(),
            stock_industry_category_cninfo=lambda symbol: pd.DataFrame())
    with pytest.raises(DataError):
        AkClient().industry_map()


def test_requests_without_timeout_get_one(monkeypatch):
    import socket
    import threading

    import requests

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    conns = []
    threading.Thread(target=lambda: conns.append(srv.accept()), daemon=True).start()  # 接受连接，从不响应
    monkeypatch.setattr(akc, "SOCKET_TIMEOUT", 0.5)
    AkClient()
    box = []

    def get():  # akshare 内部的 requests.get 都不传 timeout
        try:
            requests.get(f"http://127.0.0.1:{srv.getsockname()[1]}/")
        except requests.exceptions.Timeout as e:
            box.append(e)

    t = threading.Thread(target=get, daemon=True)
    t.start()
    t.join(5)
    srv.close()
    assert box, "requests.get 没有在超时内报错"
