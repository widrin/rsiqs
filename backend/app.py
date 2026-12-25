"""Read-only FastAPI backend for RSIQS.

Run locally with::

    uv run uvicorn backend.app:app --host 127.0.0.1 --port 8000

The API intentionally exposes no order, account, strategy, or database mutation
endpoints. It is a browser/API view over the existing SQLite state.
"""
from __future__ import annotations

import json
import math
import sqlite3
import threading
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse

from config import get_settings
from engine import metrics
from engine.store import Store
from jobs.common import BENCH_ACCOUNT
from jobs.report import MIN_RET_DAYS, resolve_db
from notify.format import account_label
from scripts.shadow_audit import audit as audit_shadow

APP_ROOT = Path(__file__).resolve().parent
INDEX_FILE = APP_ROOT / "static" / "index.html"

app = FastAPI(title="RSIQS Backend", version="0.1.0", docs_url="/docs", redoc_url="/redoc")


def _db_path() -> Path:
    return resolve_db(get_settings())


class ReadOnlyStore(Store):
    """Store-compatible reader that never runs the schema migration script."""

    def __init__(self, path: Path):
        self.conn = sqlite3.connect(
            f"file:{path.resolve().as_posix()}?mode=ro", uri=True,
            timeout=30, check_same_thread=False)
        self._lock = threading.RLock()


def _open_store() -> ReadOnlyStore:
    path = _db_path()
    if not path.exists():
        raise HTTPException(status_code=503, detail=f"database not found: {path}")
    return ReadOnlyStore(path)


def _safe(value: Any) -> Any:
    if isinstance(value, (date, pd.Timestamp)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(v) for v in value]
    return value


def _nav(store: Store, account: str, start: date | None = None,
         end: date | None = None) -> list[dict[str, Any]]:
    series = store.nav_series(account)
    if start:
        series = series[series.index >= pd.Timestamp(start)]
    if end:
        series = series[series.index <= pd.Timestamp(end)]
    return [{"date": index.date().isoformat(), "equity": float(value)}
            for index, value in series.items()]


def _summary(store: Store, account: str) -> dict[str, Any] | None:
    nav = store.nav_series(account)
    if nav.empty:
        return None
    bench = store.nav_series(BENCH_ACCOUNT)
    returns = metrics.daily_returns(nav)
    enough = len(returns) >= MIN_RET_DAYS
    bench_returns = metrics.daily_returns(bench)
    excess = metrics.excess_returns(returns, bench_returns) if not bench_returns.empty else pd.Series(dtype=float)
    return _safe({
        "account": account,
        "label": account_label(account),
        "total_return": float(nav.iloc[-1] / nav.iloc[0] - 1.0),
        "annualized_return": metrics.annualized_return(returns) if enough else float("nan"),
        "sharpe": metrics.sharpe(returns) if enough else float("nan"),
        "max_drawdown": metrics.max_drawdown(nav),
        "annualized_excess": float(excess.mean() * 252) if enough and len(excess) else float("nan"),
        "return_days": int(len(returns)),
        "last_date": nav.index[-1].date().isoformat(),
    })


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(INDEX_FILE)


@app.get("/api/health")
def health() -> dict[str, Any]:
    path = _db_path()
    if not path.exists():
        return {"status": "degraded", "read_only": True, "database": str(path), "database_exists": False}
    store = Store(path)
    try:
        latest = store.conn.execute("SELECT MAX(d) FROM nav").fetchone()[0]
        jobs = store.conn.execute(
            "SELECT job, d, status, ts FROM jobs ORDER BY d DESC, job LIMIT 20").fetchall()
    finally:
        store.conn.close()
    return {"status": "ok", "read_only": True, "database": str(path), "database_exists": True,
            "latest_nav_date": latest,
            "recent_jobs": [{"job": r[0], "date": r[1], "status": r[2], "timestamp": r[3]} for r in jobs]}


@app.get("/api/accounts")
def accounts() -> list[dict[str, Any]]:
    store = _open_store()
    try:
        result = []
        for account in store.list_accounts():
            summary = _summary(store, account)
            if summary:
                result.append(summary)
        return result
    finally:
        store.conn.close()


@app.get("/api/accounts/{account}/nav")
def account_nav(account: str, start: date | None = None, end: date | None = None) -> dict[str, Any]:
    store = _open_store()
    try:
        if account not in store.list_accounts():
            raise HTTPException(status_code=404, detail=f"unknown account: {account}")
        return {"account": account, "label": account_label(account), "points": _nav(store, account, start, end)}
    finally:
        store.conn.close()


@app.get("/api/accounts/{account}/positions")
def account_positions(account: str) -> dict[str, Any]:
    store = _open_store()
    try:
        acc = store.load_account(account)
        if acc is None:
            raise HTTPException(status_code=404, detail=f"unknown account: {account}")
        positions = []
        for position in acc.positions.values():
            positions.append({"account": account, "label": account_label(account), **_safe(position.__dict__)})
        return {"account": account, "positions": positions}
    finally:
        store.conn.close()


@app.get("/api/recommendations")
def recommendations(account: str | None = None,
                    limit: int = Query(default=30, ge=1, le=200)) -> list[dict[str, Any]]:
    store = _open_store()
    try:
        if account:
            rows = store.conn.execute(
                "SELECT d, account, picks, meta FROM recommendations WHERE account=? ORDER BY d DESC LIMIT ?",
                (account, limit)).fetchall()
        else:
            rows = store.conn.execute(
                "SELECT d, account, picks, meta FROM recommendations ORDER BY d DESC, account LIMIT ?",
                (limit,)).fetchall()
        return [{"date": row[0], "account": row[1], "label": account_label(row[1]),
                 "picks": json.loads(row[2]), "meta": json.loads(row[3])} for row in rows]
    finally:
        store.conn.close()


@app.get("/api/trials")
def trials(limit: int = Query(default=30, ge=1, le=200)) -> list[dict[str, Any]]:
    store = _open_store()
    try:
        return [_safe(item) for item in store.recent_trials(limit)]
    finally:
        store.conn.close()


@app.get("/api/shadow/audit")
def shadow_audit(account: str = "h:candidate", benchmark: str = BENCH_ACCOUNT,
                start: date | None = None, end: date | None = None) -> dict[str, Any]:
    store = _open_store()
    try:
        return _safe(audit_shadow(store, account=account, benchmark=benchmark, start=start, end=end))
    finally:
        store.conn.close()
