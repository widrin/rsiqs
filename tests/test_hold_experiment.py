# tests/test_hold_experiment.py
import importlib.util
import io
from pathlib import Path

import pytest

from engine.types import Pick
from tests.jobfakes import cal, make_dates, make_index, make_panel
from tests.test_gate_overlay import AlwaysBuy

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "hold_experiment.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("hold_experiment", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_hold_override_only_changes_expiry(mod):
    p = Pick(code="600001", name="", score=1.0, entry_max=11.0, stop=9.0, target=12.0, hold_days=5)

    class S:
        name = "s"

        def select(self, view):
            return [p]

    wrapped = mod.HoldOverride(S(), 8)
    assert wrapped.name == "s@8d"
    out = wrapped.select(None)
    assert out[0].hold_days == 8
    assert out[0].stop == 9.0 and out[0].entry_max == 11.0  # 其余字段不动


def test_run_prints_baseline_and_candidate(mod, monkeypatch):
    dates = make_dates(80)
    panel, bench = make_panel(["600001", "600002"], dates), make_index(dates)
    monkeypatch.setattr(mod, "load_strategy", lambda name: AlwaysBuy())
    monkeypatch.setattr(mod, "SPLITS", {"train": (dates[20], dates[50]), "val": (dates[51], dates[79])})
    buf = io.StringIO()
    assert mod.run("fake", (cal(dates), panel, {}, {}, bench / bench.iloc[0]), hold_days=8, out=buf) == 0
    text = buf.getvalue()
    assert "[train]" in text and "[val]" in text
    assert "基准" in text and "到期 8 天" in text and "毛年化" in text
    assert "留出" not in text
