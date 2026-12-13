# tests/test_crosscheck_bars.py
import importlib.util
import sys
from pathlib import Path

import pandas as pd
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "crosscheck_bars.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("crosscheck_bars", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_compare_ignores_missing_days_and_flags_deviation(mod):
    idx = pd.bdate_range("2026-01-05", periods=4)
    ours = pd.Series([0.01, 0.02, -0.01, float("nan")], index=idx)
    theirs = pd.Series([0.01, 0.03, -0.01, 0.02], index=idx)
    n, bad = mod.compare(ours, theirs)
    assert n == 3  # 任一边缺数据的日子不参与比对
    assert list(bad.index) == [idx[1]]
    assert bad["diff"].iloc[0] == pytest.approx(-0.01)


def test_returns_computed_from_close(mod):
    df = pd.DataFrame({"trade_date": ["2026-01-06", "2026-01-05"], "close": [11.0, 10.0]})
    pct = mod._returns(df)
    assert list(pct.index) == [pd.Timestamp("2026-01-05"), pd.Timestamp("2026-01-06")]
    assert pct.iloc[0] != pct.iloc[0]  # 首行没有前收
    assert pct.iloc[1] == pytest.approx(0.1)


def test_main_without_adata_prints_install_hint(mod, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "adata", None)  # 令 import adata 抛 ImportError
    assert mod.main([]) == 2
    assert "uv add --dev adata" in capsys.readouterr().out
