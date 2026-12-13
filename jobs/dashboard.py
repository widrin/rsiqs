"""本地看板：净值、指标、持仓、推荐、试验记录。只读 sqlite，不改任何状态。

净值曲线和指标来自引擎算好的 nav 表，口径与日报、评估器一致；持仓与推荐直接读库，
所以看板永远显示"数据库里的真实状态"，不会因为页面自己的计算产生第二套口径。

启动（只在浏览器里看，不对外暴露）：
  uv run streamlit run jobs/dashboard.py
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # streamlit 只把脚本所在目录放进 sys.path
    sys.path.insert(0, str(ROOT))

import pandas as pd
import streamlit as st

from config import get_settings
from engine import regime as regime_mod
from engine.store import Store
from jobs.report import BENCH_ACCOUNT, chart_label, report_accounts, resolve_db, summary_table
from notify.format import account_label

REGIME_KEY = "regime:latest"


def db_path() -> Path:
    return resolve_db(get_settings())


@st.cache_data(ttl=60, show_spinner=False)
def load_nav(db: str) -> pd.DataFrame:
    store = Store(db)
    try:
        series = {acc: store.nav_series(acc) for acc in [BENCH_ACCOUNT, *report_accounts(store)]}
    finally:
        store.conn.close()
    df = pd.DataFrame({k: v for k, v in series.items() if not v.empty})
    return df.sort_index()


@st.cache_data(ttl=60, show_spinner=False)
def load_summary(db: str) -> pd.DataFrame:
    store = Store(db)
    try:
        return summary_table(store)
    finally:
        store.conn.close()


@st.cache_data(ttl=60, show_spinner=False)
def load_positions(db: str) -> pd.DataFrame:
    store = Store(db)
    rows = []
    try:
        for acc in store.list_accounts():
            account = store.load_account(acc)
            if account is None:
                continue
            for p in account.positions.values():
                rows.append({"账户": account_label(acc), "代码": p.code, "名称": p.name, "数量": p.qty,
                             "可卖": p.available, "成本": round(p.cost, 3), "止损": p.stop, "目标": p.target,
                             "建仓日": p.entry_date, "到期日": p.exit_date})
    finally:
        store.conn.close()
    return pd.DataFrame(rows, columns=["账户", "代码", "名称", "数量", "可卖", "成本", "止损", "目标",
                                       "建仓日", "到期日"])


@st.cache_data(ttl=60, show_spinner=False)
def load_recommendations(db: str, limit: int = 10) -> pd.DataFrame:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)  # 只读连接：看板绝不写库
    try:
        df = pd.read_sql_query("SELECT d, account, picks FROM recommendations ORDER BY d DESC LIMIT ?",
                               con, params=(limit,))
    finally:
        con.close()
    rows = []
    for _, rec in df.iterrows():
        for pick in json.loads(rec["picks"]):
            rows.append({"日期": rec["d"], "账户": account_label(rec["account"]), "代码": pick.get("code", ""),
                         "名称": pick.get("name", ""), "打分": round(float(pick.get("score", 0.0)), 3),
                         "买入上限": pick.get("entry_max"), "止损": pick.get("stop"),
                         "目标": pick.get("target"), "持有天数": pick.get("hold_days"),
                         "仓位": pick.get("weight")})
    return pd.DataFrame(rows)


@st.cache_data(ttl=60, show_spinner=False)
def load_trials(db: str, limit: int = 30) -> pd.DataFrame:
    store = Store(db)
    try:
        trials = store.recent_trials(limit)
    finally:
        store.conn.close()
    return pd.DataFrame([{"编号": t["id"], "时间": t["ts"], "策略": t["strategy"],
                          "训练夏普": t["train_sharpe"], "验证夏普": t["val_sharpe"],
                          "过门槛": t["gate_pass"], "留出期": t["holdout_pass"]} for t in trials])


@st.cache_data(ttl=300, show_spinner=False)
def load_regime(db: str) -> dict | None:
    store = Store(db)
    try:
        raw = store.kv_get(REGIME_KEY)
    finally:
        store.conn.close()
    return raw if isinstance(raw, dict) else None


def _pct(x: float) -> str:
    return "—" if x != x else f"{x:+.2%}"


def main() -> None:
    st.set_page_config(page_title="RSIQS 看板", layout="wide")
    db = str(db_path())
    db_exists = Path(db).exists()

    st.title("RSIQS 模拟盘看板")
    if not db_exists:
        st.error(f"找不到数据库：{db}\n先跑 `uv run python -m jobs.bootstrap`。")
        return

    nav_df = load_nav(db)
    summary = load_summary(db)
    if nav_df.empty:
        st.warning("数据库里还没有净值记录，跑一次 `jobs.settle` 之后再来看。")
        return

    reg = load_regime(db)
    left, right = st.columns([3, 1])
    with left:
        st.caption(f"数据库 {db}　·　净值截至 {nav_df.index[-1].date()}　·　页面缓存 60 秒")
    with right:
        if reg:
            tag = {"bull": "🟢", "bear": "🔴", "sideways": "🟡"}.get(reg.get("state"), "⚪")
            st.metric("行情状态", f"{tag} {regime_mod.cn(reg.get('state', 'unknown'))}",
                      f"{reg.get('ret_short', 0):+.2%} / 20日")
        else:
            st.metric("行情状态", "未知")

    accounts = [c for c in nav_df.columns if c != BENCH_ACCOUNT]
    picked = st.sidebar.multiselect("对比账户", accounts, default=accounts[:3])
    st.sidebar.caption("基准（沪深300）始终参与对比")

    if picked:
        last = summary.loc[[a for a in picked if a in summary.index]]
        cols = st.columns(len(last)) if len(last) else []
        for col, (acc, row) in zip(cols, last.iterrows()):
            col.metric(account_label(acc), _pct(row["总收益"]),
                       f"超额 {_pct(row['年化超额'])} / 年")

    st.subheader("净值曲线（起点归一）")
    show = [c for c in [*picked, BENCH_ACCOUNT] if c in nav_df.columns]
    curve = nav_df[show].dropna(how="all")
    curve = curve / curve.apply(lambda s: s.dropna().iloc[0])
    curve.columns = [chart_label(c) for c in curve.columns]
    st.line_chart(curve, height=320)

    st.subheader("账户指标")
    if summary.empty:
        st.info("暂无")
    else:
        shown = summary.copy()
        shown["账户"] = [account_label(i) for i in shown.index]
        st.dataframe(shown.set_index("账户"), width="stretch",
                     column_config={
                         "总收益": st.column_config.NumberColumn(format="%.2f%%"),
                         "年化": st.column_config.NumberColumn(format="%.2f%%"),
                         "夏普": st.column_config.NumberColumn(format="%.2f"),
                         "最大回撤": st.column_config.NumberColumn(format="%.2f%%"),
                         "年化超额": st.column_config.NumberColumn(format="%.2f%%"),
                     })

    st.subheader("当前持仓")
    positions = load_positions(db)
    if positions.empty:
        st.info("空仓")
    else:
        st.dataframe(positions, width="stretch", hide_index=True)

    st.subheader("最近推荐")
    recs = load_recommendations(db, 10)
    if recs.empty:
        st.info("暂无推荐记录")
    else:
        st.dataframe(recs, width="stretch", hide_index=True)

    st.subheader("策略试验")
    trials = load_trials(db)
    if trials.empty:
        st.info("还没有试验记录")
    else:
        st.dataframe(trials, width="stretch", hide_index=True)

    st.caption("完整 tearsheet：`uv run python -m jobs.report`（输出到 reports/）")


main()
