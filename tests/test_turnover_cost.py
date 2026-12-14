# tests/test_turnover_cost.py
import importlib.util
import io
from datetime import date
from pathlib import Path

import pytest

from engine.types import Fill
from tests.jobfakes import cal, make_dates, make_index, make_panel
from tests.test_gate_overlay import AlwaysBuy

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "turnover_cost.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("turnover_cost", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _pairs():
    buy = Fill(date=date(2026, 1, 5), code="600001", side="BUY", qty=100, price=10.0,
               fee=5.0, reason="")
    sell = Fill(date=date(2026, 1, 9), code="600001", side="SELL", qty=100, price=11.0,
                fee=6.0, reason="止盈")
    return [(buy, sell)]


def test_per_trade_cost_and_weighted_pnl(mod):
    pt = mod.per_trade(_pairs(), slip_bps=10.0)
    assert pt["n"] == 1
    assert pt["notional"] == pytest.approx(1_000)
    assert pt["cost"] == pytest.approx((11.0 + 2.0) / 1_000)  # 佣金税费 + 双边 10bps
    assert pt["pnl"] == pytest.approx(0.10)
    assert pt["net"] == pytest.approx(0.10 - 0.013)


def test_per_trade_handles_empty(mod):
    pt = mod.per_trade([], slip_bps=10.0)
    assert pt["n"] == 0 and pt["cost"] != pt["cost"]  # NaN


def test_sensitivity_adjusts_net_from_10bps_baseline(mod):
    rows = [{"fee": 0.02, "turnover": 20.0}, {"fee": 0.02, "turnover": 20.0}]
    out = mod.sensitivity(rows, ann_return=0.10, bps_list=(5.0, 10.0))
    assert out[0]["cost"] == pytest.approx(0.03)   # 2% + 20x × 5bps
    assert out[1]["cost"] == pytest.approx(0.04)   # 2% + 20x × 10bps
    assert out[1]["net"] == pytest.approx(0.10)    # 基准假设下等于回测净年化
    assert out[0]["net"] == pytest.approx(0.11)    # 滑点更低 → 净年化上调基准成本差


def test_probe_prints_cost_table(mod, monkeypatch):
    dates = make_dates(80)
    panel, bench = make_panel(["600001", "600002"], dates), make_index(dates)
    monkeypatch.setattr(mod, "load_strategy", lambda name: AlwaysBuy())
    monkeypatch.setattr(mod, "SPLITS", {"train": (dates[20], dates[50]), "val": (dates[51], dates[79])})
    buf = io.StringIO()
    assert mod.probe("fake", (cal(dates), panel, {}, {}, bench / bench.iloc[0]), out=buf) == 0
    text = buf.getvalue()
    assert "[train]" in text and "[val]" in text
    assert "单笔往返成本" in text and "滑点假设" in text and "需要年笔数" in text
    assert "留出" not in text
