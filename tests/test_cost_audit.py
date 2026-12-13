# tests/test_cost_audit.py
import importlib.util
import io
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from tests.jobfakes import cal, make_dates, make_index, make_panel
from tests.test_gate_overlay import AlwaysBuy

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "cost_audit.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("cost_audit", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _fill(d, side, qty, price, fee, reason="测试"):
    from engine.types import Fill

    return Fill(date=d, code="600001", side=side, qty=qty, price=price, fee=fee, reason=reason)


def test_by_year_costs_are_shares_of_average_nav(mod):
    idx = pd.to_datetime(["2025-12-30", "2025-12-31"])
    nav = pd.Series([100_000.0, 100_000.0], index=idx)
    fills = [_fill(date(2025, 12, 30), "BUY", 100, 10.0, 5.0),
             _fill(date(2025, 12, 31), "SELL", 100, 12.0, 6.0)]
    rows = mod.by_year(fills, nav)
    assert [r["year"] for r in rows] == [2025]
    r = rows[0]
    assert (r["buy"], r["sell"]) == (1, 1)
    assert r["turnover"] == pytest.approx(2_200 / 100_000)
    assert r["fee"] == pytest.approx(11 / 100_000)
    assert r["slip"] == pytest.approx(2_200 * 0.001 / 100_000)  # 10bps 单边估算
    assert r["total"] == pytest.approx(r["fee"] + r["slip"])


def test_by_year_splits_years_separately(mod):
    idx = pd.to_datetime(["2025-12-31", "2026-01-05"])
    nav = pd.Series([100_000.0, 200_000.0], index=idx)
    fills = [_fill(date(2025, 12, 31), "BUY", 100, 10.0, 5.0),
             _fill(date(2026, 1, 5), "SELL", 100, 12.0, 6.0)]
    rows = mod.by_year(fills, nav)
    assert [r["year"] for r in rows] == [2025, 2026]
    assert rows[1]["turnover"] == pytest.approx(1_200 / 200_000)  # 用当年的平均净值做分母


def test_by_reason_groups_sells_and_counts_cost(mod):
    fills = [_fill(date(2025, 12, 30), "BUY", 100, 10.0, 5.0),
             _fill(date(2025, 12, 31), "SELL", 100, 12.0, 6.0, "止盈"),
             _fill(date(2025, 12, 31), "SELL", 100, 8.0, 4.0, "止损")]
    rows = mod.by_reason(fills)
    assert [r["reason"] for r in rows] == ["止盈", "买入", "止损"]  # 按成交额降序
    buy = rows[1]
    assert buy["count"] == 1 and buy["share"] == pytest.approx(1_000 / 3_000)
    assert buy["cost"] == pytest.approx(5.0 + 1_000 * 0.001)
    assert sum(r["share"] for r in rows) == pytest.approx(1.0)


def test_summary_adds_cost_back_to_gross_return(mod):
    s = mod.summary([{"total": 0.03}, {"total": 0.05}], ann_return=0.10)
    assert s["cost"] == pytest.approx(0.04)
    assert s["gross"] == pytest.approx(0.14)
    assert s["share"] == pytest.approx(0.4)


def test_audit_prints_cost_table_for_train_and_val(mod, monkeypatch):
    dates = make_dates(80)
    panel, bench = make_panel(["600001", "600002"], dates), make_index(dates)
    monkeypatch.setattr(mod, "load_strategy", lambda name: AlwaysBuy())
    monkeypatch.setattr(mod, "SPLITS", {"train": (dates[20], dates[50]), "val": (dates[51], dates[79])})
    buf = io.StringIO()
    assert mod.audit("fake", (cal(dates), panel, {}, {}, bench / bench.iloc[0]), out=buf) == 0
    text = buf.getvalue()
    assert "[train]" in text and "[val]" in text
    assert "年均成本" in text and "毛年化" in text
    assert "留出" not in text
