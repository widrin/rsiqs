from datetime import date, timedelta

import pytest

from engine.store import Store
from engine.types import Pick
from scripts.shadow_audit import audit


def pick(code="600000"):
    return Pick(code=code, name="测试", score=1.0, entry_max=10.0, stop=9.0,
                target=11.0, hold_days=5, weight=0.05, reason="shadow")


def test_audit_reports_sample_and_forward_metrics():
    store = Store(":memory:")
    start = date(2026, 1, 1)
    for i in range(3):
        d = start + timedelta(days=i)
        store.record_nav("h:candidate", d, 100.0 * (1 + 0.01 * i))
        store.record_nav("h:active", d, 100.0 * (1 + 0.005 * i))
        store.record_nav("bench:csi300", d, 100.0)
        store.save_recommendation(d, "h:candidate", [pick()] if i else [], {})

    report = audit(store, start=start, end=start + timedelta(days=2),
                   min_recommendation_days=2, min_return_days=2)

    assert report["recommendations"] == {
        "recommendation_days": 3,
        "effective_recommendation_days": 2,
        "pick_count": 2,
        "first_recommendation": "2026-01-01",
        "last_recommendation": "2026-01-03",
    }
    assert report["metrics"]["n_days"] == 2
    assert report["metrics"]["total_return"] == pytest.approx(0.02)
    assert report["sample_sufficient"] is True


def test_audit_warns_when_shadow_has_no_effective_sample():
    store = Store(":memory:")
    d = date(2026, 1, 1)
    store.record_nav("h:candidate", d, 100.0)
    store.record_nav("h:candidate", d + timedelta(days=1), 101.0)
    store.record_nav("bench:csi300", d, 100.0)
    store.record_nav("bench:csi300", d + timedelta(days=1), 100.0)
    store.save_recommendation(d, "h:candidate", [], {})

    report = audit(store, min_recommendation_days=1, min_return_days=2)

    assert report["sample_sufficient"] is False
    assert any("有效推荐日仅 0 天" in warning for warning in report["warnings"])
