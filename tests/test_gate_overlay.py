# tests/test_gate_overlay.py
import importlib.util
from pathlib import Path

import pandas as pd
import pytest

from engine.types import Pick
from tests.jobfakes import cal, make_dates, make_index, make_panel

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "gate_overlay.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("gate_overlay", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_position_factor_is_a_linear_ramp(mod):
    br = pd.Series([0.0, 0.15, 0.325, 0.5, 0.9, float("nan")])
    k = mod.position_factor(br)
    assert k.iloc[:5].tolist() == pytest.approx([0.0, 0.0, 0.5, 1.0, 1.0])  # 15% 空仓、50% 满仓、中间线性
    assert k.iloc[5] == 1.0  # 广度缺失（MA 未成形）按满仓


def test_breadth_counts_stocks_above_ma(mod):
    idx = pd.bdate_range("2026-01-05", periods=3)
    panel = {"a": pd.DataFrame({"close": [10.0, 11.0, 12.0]}, index=idx),
             "b": pd.DataFrame({"close": [10.0, 9.0, 8.0]}, index=idx)}
    br = mod.breadth(panel, window=2)
    assert br.iloc[0] != br.iloc[0]  # 窗口没成形
    assert br.iloc[1] == pytest.approx(0.5)
    assert br.iloc[2] == pytest.approx(0.5)


def test_overlay_uses_previous_day_signal(mod):
    idx = pd.bdate_range("2026-01-05", periods=3)
    nav = pd.Series([100.0, 110.0, 121.0], index=idx)
    k = pd.Series([1.0, 0.5, 0.0], index=idx)
    out = mod.apply_overlay(nav, k)
    assert out.iloc[0] == 100.0
    assert out.iloc[1] == pytest.approx(110.0)         # 乘以 t-1 的 k=1
    assert out.iloc[2] == pytest.approx(110.0 * 1.05)  # 乘以 t-1 的 k=0.5


class AlwaysBuy:
    name = "always_buy"

    def select(self, view):
        out = []
        for code in view.codes():
            h = view.history(code, 1)
            if len(h):
                last = float(h["close"].iloc[-1])
                out.append(Pick(code, "", 1.0, last * 1.05, last * 0.5, last * 2.0, 3))
        return out


def test_run_reports_train_and_val_but_never_holdout(mod, monkeypatch):
    import io

    dates = make_dates(80)
    panel, bench = make_panel(["600001", "600002", "000003"], dates), make_index(dates)
    monkeypatch.setattr(mod, "load_strategy", lambda name: AlwaysBuy())
    monkeypatch.setattr(mod, "SPLITS", {"train": (dates[20], dates[50]), "val": (dates[51], dates[79])})
    buf = io.StringIO()
    deps = (cal(dates), panel, {}, {}, bench / bench.iloc[0])
    assert mod.run("fake", deps, out=buf) == 0
    text = buf.getvalue()
    assert "[train]" in text and "[val]" in text
    assert "无闸" in text and "线性闸" in text
    assert "holdout" not in text and "留出" not in text
