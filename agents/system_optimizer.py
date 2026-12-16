"""周末系统级自优化：用现有 LLM 生成小步补丁，验证后提交并尽力推送。"""
from __future__ import annotations

import json
import logging
import subprocess
import sys
from datetime import date
from pathlib import Path

from pydantic import BaseModel, Field

from agents.llm import LLM
from agents.playbook import git_commit, git_push
from config import Settings
from engine.integrity import verify, write_manifest
from engine.store import Store

log = logging.getLogger(__name__)
MAX_PATCH_CHARS = 50_000
TEST_TIMEOUT = 1_800
LOG_LINES = 240
FORBIDDEN = (".git/", ".venv/", "logs/", "data/rsiqs.sqlite", "trials.db")


class OptimizationProposal(BaseModel):
    diagnosis: str = Field(description="最重要的可验证问题")
    hypothesis: str = Field(description="本次改动验证的工程假设")
    patch: str = Field(default="", description="完整 git unified diff")
    expected_effect: str = Field(description="预期对收益、风险或可靠性的影响")
    done: bool = Field(default=False, description="证据不足时为 true")


SYSTEM = """你是 RSIQS 的系统级自优化工程师。请根据运行日志、任务状态和策略试验提出一次小而可验证的改动。
目标是提升扣成本后相对沪深300的滚动超额收益，同时严格控制最大回撤、换手率、数据完整性和任务可靠性。
允许修改整个仓库源码、测试、文档和配置，包括 engine、data、jobs、agents、strategies、playbook。
禁止修改 .env、密钥、数据库、日志和 .git 内容。每次只处理一个根因，避免大重构和无关格式化。
没有足够证据或改动风险过大时返回 done=true 且 patch 为空。需要改动时 patch 必须是可直接 git apply 的 unified diff，不能用 markdown 围栏，不能包含 commit 或 push 命令。
不要只改测试掩盖问题，必要的代码改动必须配套测试。"""


def _command(root: Path, args: list[str], timeout: int = TEST_TIMEOUT) -> tuple[int, str]:
    try:
        proc = subprocess.run(args, cwd=root, text=True, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        return 124, f"timeout: {exc}"
    return proc.returncode, (proc.stdout + "\n" + proc.stderr)[-12_000:]


def _dirty(root: Path) -> bool:
    code, output = _command(root, ["git", "status", "--porcelain"])
    return code != 0 or bool(output.strip())


def _context(settings: Settings, store: Store) -> str:
    root = Path(settings.root)
    memory_path = root / "docs" / "system_optimization_memory.md"
    memory = memory_path.read_text(encoding="utf-8") if memory_path.is_file() else "暂无长期反馈"
    log_path = root / "logs" / "jobs.log"
    logs = ""
    if log_path.is_file():
        logs = "\n".join(log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-LOG_LINES:])
    jobs = store.conn.execute("SELECT job, d, status FROM jobs ORDER BY d DESC, job LIMIT 80").fetchall()
    job_text = "\n".join(f"{job} {day} {status}" for job, day, status in jobs)
    trials = store.recent_trials(12)
    trial_text = "\n".join(
        f"{row['ts']} {row['strategy']} train={row['train_sharpe']} val={row['val_sharpe']} gate={row['gate_pass']} holdout={row['holdout_pass']}"
        for row in trials
    ) or "暂无试验记录"
    scans = store.conn.execute(
        "SELECT d, context FROM candidates WHERE d >= ? ORDER BY d DESC LIMIT 20",
        (date.today().replace(day=1).isoformat(),),
    ).fetchall()
    scan_rows = []
    for day, raw in scans:
        try:
            context = json.loads(raw)
            diag = context.get("scan_diagnostics", {})
            strategy = diag.get("strategy") or {}
            if strategy.get("reason") == "drawdown_stop" or not context.get("picks"):
                scan_rows.append(
                    f"{day}: available={diag.get('available')}/{diag.get('universe')}, "
                    f"reason={strategy.get('reason')}, breadth={strategy.get('breadth')}, "
                    f"market_return_20d={strategy.get('market_return_20d')}, "
                    f"median_drawdown={strategy.get('median_drawdown')}, "
                    f"thresholds={strategy.get('dd_slow')}/{strategy.get('dd_stop')}"
                )
        except (TypeError, ValueError):
            continue
    counts = store.conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(CASE WHEN gate_pass=0 THEN 1 ELSE 0 END), 0) "
        "FROM trials WHERE substr(ts, 1, 10) >= ?",
        (date.today().replace(day=1).isoformat(),),
    ).fetchone()
    scan_text = "\n".join(scan_rows) or "近期无连续空仓或风控拦截记录"
    return (f"日期：{date.today().isoformat()}\n长期反馈：\n{memory}\n任务：\n{job_text or '暂无'}\n盘前扫描摘要：\n{scan_text}\n本月试验未过门槛：{counts[1]}/{counts[0]}\n最近试验：\n{trial_text}\n日志：\n{logs or '暂无'}")[-60_000:]


def _patch_paths(patch: str) -> list[str]:
    paths = set()
    for line in patch.splitlines():
        if line.startswith("+++ b/") or line.startswith("--- a/"):
            path = line[6:].strip()
            if path != "/dev/null":
                paths.add(path)
    return sorted(paths)


def _valid_paths(paths: list[str]) -> bool:
    return bool(paths) and all(
        not path.startswith("../") and "/../" not in path and not path.startswith(FORBIDDEN)
        and path not in {".env", ".env.example"} for path in paths)


def _apply(root: Path, patch: str) -> bool:
    check = subprocess.run(["git", "apply", "--check", "--whitespace=error-all", "-"],
                           cwd=root, input=patch, text=True, capture_output=True)
    if check.returncode:
        log.warning("system optimization patch check failed: %s", check.stderr[-4000:])
        return False
    applied = subprocess.run(["git", "apply", "--whitespace=error-all", "-"],
                             cwd=root, input=patch, text=True, capture_output=True)
    return applied.returncode == 0


def run_system_optimization(settings: Settings, store: Store, notifier, llm=None) -> dict:
    """运行一次系统级优化，验证失败回滚，commit 成功后 push 失败也保留 commit。"""
    root = Path(settings.root)
    result = {"status": "noop", "diagnosis": "", "commit": None, "pushed": False}
    if _dirty(root):
        result["status"] = "dirty"
        log.warning("system optimization skipped because worktree is dirty")
        return result
    try:
        proposal = (llm or LLM(settings, store)).parse(
            "system_optimization", SYSTEM, _context(settings, store), OptimizationProposal, timeout=1800.0)
    except Exception as exc:
        result["status"] = "llm_error"
        log.warning("system optimization LLM failed: %s: %s", type(exc).__name__, exc)
        return result
    result["diagnosis"] = proposal.diagnosis
    patch = proposal.patch.strip()
    if proposal.done or not patch:
        log.info("system optimization no-op: %s", proposal.diagnosis)
        return result
    paths = _patch_paths(patch)
    if len(patch) > MAX_PATCH_CHARS or not _valid_paths(paths) or not _apply(root, patch):
        result["status"] = "rejected"
        return result
    try:
        code, output = _command(root, [sys.executable, "-m", "pytest", "-q"])
        if code != 0:
            raise RuntimeError(f"pytest failed: {output}")
        if any(path.startswith("engine/") for path in paths):
            write_manifest(root)
        changed = _command(root, ["git", "status", "--porcelain"])[1].splitlines()
        if verify(root):
            raise RuntimeError("integrity check failed")
        tracked = [line[3:] for line in changed if len(line) >= 4]
        if git_commit(tracked, f"optimize: {date.today().isoformat()} {proposal.hypothesis[:180]}") is not True:
            raise RuntimeError("git commit failed")
        result["status"] = "committed"
        result["commit"] = _command(root, ["git", "rev-parse", "HEAD"])[1].strip()
        result["pushed"] = git_push()
        return result
    except Exception as exc:
        subprocess.run(
            ["git", "apply", "-R", "--whitespace=nowarn", "-"], cwd=root,
            input=patch, text=True, capture_output=True)
        result["status"] = "validation_failed"
        log.warning("system optimization rolled back: %s", exc)
        return result
