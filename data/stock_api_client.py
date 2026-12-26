"""HTTP client for the optional stock-api Node sidecar."""
from __future__ import annotations

from datetime import date

import pandas as pd
import requests


class StockApiError(RuntimeError):
    pass


class StockApiClient:
    def __init__(self, base_url: str, timeout: float = 8.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _get(self, path: str, params: dict) -> dict:
        try:
            response = requests.get(f"{self.base_url}{path}", params=params, timeout=self.timeout)
            response.raise_for_status()
            body = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise StockApiError(str(exc)) from exc
        if not isinstance(body, dict):
            raise StockApiError("stock-api returned a non-object response")
        if body.get("error"):
            raise StockApiError(str(body["error"]))
        return body

    def health(self) -> dict:
        return self._get("/health", {})

    def inspect(self, code: str) -> dict:
        return self._get("/inspect", {"code": code})

    def kline(self, code: str, start: date | None = None, end: date | None = None,
              adjust: str = "none", count: int = 5000) -> pd.DataFrame:
        body = self._get("/kline", {"code": code, "period": "day", "adjust": adjust, "count": count})
        rows = body.get("klines", [])
        columns = ["date", "open", "high", "low", "close", "volume"]
        if not rows:
            return pd.DataFrame(columns=columns)
        out = pd.DataFrame(rows)
        missing = [column for column in columns if column not in out.columns]
        if missing:
            raise StockApiError(f"kline missing fields: {missing}")
        out = out[columns].copy()
        out["date"] = pd.to_datetime(out["date"]).dt.normalize()
        for column in columns[1:]:
            out[column] = pd.to_numeric(out[column], errors="coerce")
        if start:
            out = out[out["date"] >= pd.Timestamp(start)]
        if end:
            out = out[out["date"] <= pd.Timestamp(end)]
        return out.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)
