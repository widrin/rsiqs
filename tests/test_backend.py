from datetime import date, timedelta

from fastapi.testclient import TestClient

import config
from engine.ledger import Account
from engine.store import Store
from engine.types import Pick


def _seed(path):
    store = Store(path)
    store.save_account(Account(name="h:active", cash=100_000.0))
    store.save_account(Account(name="h:candidate", cash=100_000.0))
    for i in range(3):
        day = date(2026, 1, 5) + timedelta(days=i)
        store.record_nav("h:active", day, 100_000 + i * 100)
        store.record_nav("h:candidate", day, 100_000 - i * 100)
        store.record_nav("bench:csi300", day, 100_000)
        store.save_recommendation(day, "h:candidate", [Pick("600000", "测试", 1, 10, 9, 11, 5)], {})
    store.conn.close()


def test_backend_is_read_only_and_exposes_dashboard_data(tmp_path, monkeypatch):
    db = tmp_path / "rsiqs.sqlite"
    _seed(db)
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "missing.env")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("DB_PATH", str(db))

    from backend.app import app
    client = TestClient(app)
    assert client.get("/api/health").json()["status"] == "ok"
    assert len(client.get("/api/accounts").json()) == 2
    assert len(client.get("/api/accounts/h:candidate/nav").json()["points"]) == 3
    assert client.get("/api/recommendations?account=h:candidate").json()[0]["account"] == "h:candidate"
    assert client.get("/api/shadow/audit?account=h:candidate").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/api/accounts/h:candidate").status_code == 404

    check = Store(db)
    assert check.conn.execute("select count(*) from nav").fetchone()[0] == 9
    check.conn.close()
