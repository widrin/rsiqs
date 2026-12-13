# tests/test_stop_loss_diag.py
import importlib.util
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from engine.types import Fill

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "stop_loss_diag.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("stop_loss_diag", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _fill(d, side, code, price, reason=""):
    return Fill(date=d, code=code, side=side, qty=100, price=price, fee=0.0, reason=reason)


def test_pair_fills_pairs_fifo(mod):
    fills = [_fill(date(2026, 1, 5), "BUY", "600001", 10.0),
             _fill(date(2026, 1, 8), "SELL", "600001", 9.5, "止损"),
             _fill(date(2026, 1, 9), "BUY", "600001", 9.4),
             _fill(date(2026, 1, 12), "SELL", "600001", 9.0, "止损")]
    pairs = mod.pair_fills(fills)
    assert len(pairs) == 2
    assert [b.date for b, _ in pairs] == [date(2026, 1, 5), date(2026, 1, 9)]
    assert [s.date for _, s in pairs] == [date(2026, 1, 8), date(2026, 1, 12)]


def test_forward_return_from_sell_close_and_none_when_short(mod):
    idx = pd.bdate_range("2026-01-05", periods=5)
    df = pd.DataFrame({"close": [10.0, 10.2, 10.4, 10.6, 10.8]}, index=idx)
    assert mod.forward_return(df, idx[0].date(), 2, 10.0) == pytest.approx(0.04)
    assert mod.forward_return(df, idx[3].date(), 5, 10.6) is None  # 数据不够


def test_stop_loss_stats_aggregates_hold_pnl_and_forward(mod):
    idx = pd.bdate_range("2026-01-05", periods=7)
    up = pd.DataFrame({"close": [10.0, 10.0, 10.1, 10.2, 10.3, 10.4, 10.5]}, index=idx)
    down = pd.DataFrame({"close": [10.0, 10.0, 9.9, 9.8, 9.7, 9.6, 9.5]}, index=idx)
    panel = {"600001": up, "600002": down}
    d0, d1 = idx[0].date(), idx[1].date()
    fills = [_fill(d0, "BUY", "600001", 10.0), _fill(d1, "SELL", "600001", 9.5, "止损"),
             _fill(d0, "BUY", "600002", 10.0), _fill(d1, "SELL", "600002", 9.5, "止损")]
    st = mod.stop_loss_stats(mod.pair_fills(fills), panel, horizons=(5,))
    assert st["n"] == 2
    assert st["hold"] == [1, 1]
    assert st["pnl"] == pytest.approx([-0.05, -0.05])  # 卖出价 / 买入价 - 1
    f = st["fwd"][5]
    assert f["n"] == 2
    assert f["mean"] == pytest.approx(0.0)  # 一笔 +5%、一笔 -5%
    assert f["up"] == pytest.approx(0.5)


def test_by_exit_ranks_reasons_by_total_pnl(mod):
    d0, d1 = date(2026, 1, 5), date(2026, 1, 9)
    fills = [_fill(d0, "BUY", "600001", 10.0), _fill(d1, "SELL", "600001", 11.0, "止盈"),
             _fill(d0, "BUY", "600002", 10.0), _fill(d1, "SELL", "600002", 9.0, "止损"),
             _fill(d0, "BUY", "600003", 10.0), _fill(d1, "SELL", "600003", 10.5, "到期")]
    rows = mod.by_exit(mod.pair_fills(fills))
    assert [r["reason"] for r in rows] == ["止盈", "到期", "止损"]  # 按合计盈亏降序
    assert rows[0]["win"] == 1.0 and rows[0]["mean"] == pytest.approx(0.10)
    assert rows[2]["total"] == pytest.approx(-0.10)
    assert rows[2]["win"] == 0.0
    assert all(r["hold"] == 4 for r in rows)


def test_only_stop_loss_sells_are_counted(mod):
    idx = pd.bdate_range("2026-01-05", periods=7)
    df = pd.DataFrame({"close": [10.0] * 7}, index=idx)
    d0, d1 = idx[0].date(), idx[1].date()
    fills = [_fill(d0, "BUY", "600001", 10.0), _fill(d1, "SELL", "600001", 11.0, "止盈")]
    st = mod.stop_loss_stats(mod.pair_fills(fills), {"600001": df}, horizons=(5,))
    assert st["n"] == 0
    assert st["fwd"][5]["n"] == 0
