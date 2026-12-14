# tests/test_target_experiment.py
import importlib.util
import io
from pathlib import Path

import pytest

from engine.types import Pick
from tests.jobfakes import cal, make_dates, make_index, make_panel
from tests.test_gate_overlay import AlwaysBuy

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "target_experiment.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("target_experiment", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _pick():
    # close = (target + 2×stop) / 3 = (11.2 + 18.8) / 3 = 10.0，目标距离 1.2
    return Pick(code="600001", name="", score=1.0, entry_max=10.3, stop=9.4, target=11.2,
                hold_days=5)


def test_target_scale_widens_target_distance_only(mod):
    p = _pick()

    class S:
        name = "s"

        def select(self, view):
            return [p]

    wrapped = mod.TargetScale(S(), 1.2)
    assert wrapped.name == "s@target×1.2"
    out = wrapped.select(None)[0]
    assert out.target == pytest.approx(11.44)  # 10.0 + 1.2 × 1.2
    assert out.stop == 9.4 and out.entry_max == 10.3 and out.hold_days == 5


def test_run_prints_baseline_and_candidate(mod, monkeypatch):
    dates = make_dates(80)
    panel, bench = make_panel(["600001", "600002"], dates), make_index(dates)
    monkeypatch.setattr(mod, "load_strategy", lambda name: AlwaysBuy())
    monkeypatch.setattr(mod, "SPLITS", {"train": (dates[20], dates[50]), "val": (dates[51], dates[79])})
    buf = io.StringIO()
    assert mod.run("fake", (cal(dates), panel, {}, {}, bench / bench.iloc[0]), mult=1.2, out=buf) == 0
    text = buf.getvalue()
    assert "[train]" in text and "[val]" in text
    assert "基准" in text and "目标 ×1.2" in text and "止盈/到期/止损" in text
    assert "留出" not in text
