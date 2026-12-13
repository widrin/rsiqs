import numpy as np
import pandas as pd
import pytest

import config
from engine import metrics
from engine.ledger import Account
from engine.store import Store
from jobs import report

BENCH = report.BENCH_ACCOUNT


def _returns_series(n=60, start="2026-01-05", drift=0.0008, seed=3):
    idx = pd.bdate_range(start, periods=n)
    rets = np.random.default_rng(seed).normal(drift, 0.01, n)
    return 100_000.0 * np.cumprod(1.0 + rets), idx


def _add_account(store, name, n=60, drift=0.0008, seed=3):
    nav, idx = _returns_series(n=n, drift=drift, seed=seed)
    store.save_account(Account(name=name, cash=0.0))
    for d, v in zip(idx, nav):
        store.record_nav(name, d.date(), float(v))


def _seed(tmp_path, accounts=("h:active", "q:demo"), n=60, with_bench=True):
    store = Store(tmp_path / "rsiqs.sqlite")
    for i, acc in enumerate(accounts):
        _add_account(store, acc, n=n, seed=3 + i)
    if with_bench:
        _add_account(store, BENCH, n=n, drift=0.0002, seed=99)
    return store


def _nav_of(store, account):
    return store.nav_series(account)


def test_summary_table_matches_engine_metrics(tmp_path):
    store = _seed(tmp_path)
    table = report.summary_table(store)
    assert list(table.index) == ["h:active", "q:demo"]  # 基准不进表
    assert list(table.columns) == report._SUMMARY_COLS

    nav, bench = _nav_of(store, "h:active"), _nav_of(store, BENCH)
    r = metrics.daily_returns(nav)
    ex = metrics.excess_returns(r, metrics.daily_returns(bench))
    row = table.loc["h:active"]
    assert row["总收益"] == pytest.approx(nav.iloc[-1] / nav.iloc[0] - 1.0)
    assert row["年化"] == pytest.approx(metrics.annualized_return(r))
    assert row["夏普"] == pytest.approx(metrics.sharpe(r))
    assert row["最大回撤"] == pytest.approx(metrics.max_drawdown(nav))
    assert row["年化超额"] == pytest.approx(float(ex.mean() * 252))
    assert row["收益天数"] == len(r)
    assert row["名称"] == "LLM现任（h:active）"


def test_summary_table_without_benchmark_leaves_excess_empty(tmp_path):
    store = _seed(tmp_path, with_bench=False)
    table = report.summary_table(store)
    assert table["年化超额"].isna().all()


def test_summary_table_blanks_annualized_on_short_history(tmp_path):
    store = _seed(tmp_path, n=10)
    table = report.summary_table(store)
    row = table.loc["h:active"]
    assert row["收益天数"] == 9
    assert row["总收益"] == row["总收益"]  # 有限值
    assert row["年化"] != row["年化"]  # NaN：样本太短不给年化
    assert row["夏普"] != row["夏普"]
    assert row["年化超额"] != row["年化超额"]


def test_write_tearsheet_skips_short_history(tmp_path):
    store = _seed(tmp_path, n=10)
    out = tmp_path / "reports"
    assert report.write_tearsheet("h:active", _nav_of(store, "h:active"), _nav_of(store, BENCH), out) is None
    assert not out.exists()


def test_build_reports_writes_html(tmp_path):
    store = _seed(tmp_path)
    store.save_account(Account(name="h:empty", cash=0.0))
    store.record_nav("h:empty", pd.Timestamp("2026-01-05").date(), 100_000.0)  # 只有起点，没有收益
    out = tmp_path / "reports"
    made = report.build_reports(store, out)
    assert [p.name for p in made] == ["tearsheet_h_active.html", "tearsheet_q_demo.html"]
    for path in made:
        assert path.exists() and path.stat().st_size > 10_000
    assert "monthly" in made[0].read_text(encoding="utf-8").lower()


def test_dashboard_renders(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    store = _seed(tmp_path)
    store.conn.close()
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "absent.env")  # 不读本机 .env
    monkeypatch.setenv("LLM_BASE_URL", "https://example.invalid/api/v3")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "rsiqs.sqlite"))

    at = AppTest.from_file(str(report.__file__).replace("report.py", "dashboard.py"), default_timeout=180)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert not at.error
    assert at.title[0].value == "RSIQS 模拟盘看板"
    assert any(m.label == "行情状态" for m in at.metric)


def test_dashboard_handles_missing_db(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "absent.env")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.invalid/api/v3")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "nope.sqlite"))

    at = AppTest.from_file(str(report.__file__).replace("report.py", "dashboard.py"), default_timeout=180)
    at.run()
    assert not at.exception
    assert at.error and "bootstrap" in at.error[0].value
