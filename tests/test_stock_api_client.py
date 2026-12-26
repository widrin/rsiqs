from datetime import date

import pandas as pd
import pytest

from data.stock_api_client import StockApiClient, StockApiError


def test_kline_normalizes_and_filters(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"klines": [
                {"date": "2026-01-01", "open": "10", "high": "11", "low": "9", "close": "10.5", "volume": "100"},
                {"date": "2026-01-02", "open": 11, "high": 12, "low": 10, "close": 11, "volume": 200},
            ]}

    monkeypatch.setattr("data.stock_api_client.requests.get", lambda *args, **kwargs: Response())
    out = StockApiClient("http://sidecar").kline("600000", start=date(2026, 1, 2))
    assert list(out["date"]) == [pd.Timestamp("2026-01-02")]
    assert out.iloc[0]["close"] == pytest.approx(11.0)


def test_kline_rejects_missing_contract_fields(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"klines": [{"date": "2026-01-01", "close": 10}]}

    monkeypatch.setattr("data.stock_api_client.requests.get", lambda *args, **kwargs: Response())
    with pytest.raises(StockApiError, match="missing fields"):
        StockApiClient("http://sidecar").kline("600000")


def test_index_daily_uses_sidecar_candidate(monkeypatch):
    from data.akshare_client import AkClient

    client = AkClient(stock_api_url="http://sidecar", min_interval=0)
    client.stock_api = type("FakeSidecar", (), {
        "kline": lambda self, code, adjust="none": pd.DataFrame({
            "date": pd.to_datetime(["2026-01-01", "2026-01-02"]),
            "open": [100, 101], "high": [101, 102], "low": [99, 100],
            "close": [100.5, 101.5], "volume": [1, 2],
        })
    })()
    monkeypatch.setattr(client, "_call", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("fallback unavailable")))
    out = client.index_daily("sh000300")
    assert out.iloc[-1] == pytest.approx(101.5)
    assert out.index[-1] == pd.Timestamp("2026-01-02")
