from pathlib import Path
from types import SimpleNamespace

from agents import system_optimizer


def test_patch_paths_and_forbidden_paths():
    patch = "--- a/jobs/a.py\n+++ b/jobs/a.py\n@@\n-x\n+y\n"
    paths = system_optimizer._patch_paths(patch)
    assert paths == ["jobs/a.py"]
    assert system_optimizer._valid_paths(paths)
    assert not system_optimizer._valid_paths([".env"])
    assert not system_optimizer._valid_paths(["logs/jobs.log"])
    assert system_optimizer._patch_paths("--- a/jobs/old.py\n+++ /dev/null\n") == ["jobs/old.py"]


def test_system_optimization_commits_then_pushes(tmp_path, monkeypatch):
    (tmp_path / "docs").mkdir()
    (tmp_path / "logs").mkdir()
    (tmp_path / "jobs").mkdir()
    (tmp_path / "engine").mkdir()
    patch = "--- /dev/null\n+++ b/jobs/optimized.py\n@@ -0,0 +1 @@\n+value = 1\n"
    proposal = SimpleNamespace(diagnosis="任务重试过密", hypothesis="减少重复请求", patch=patch, done=False)
    calls = []

    class FakeLLM:
        def parse(self, *args, **kwargs):
            return proposal

    def command(root, args, timeout=system_optimizer.TEST_TIMEOUT):
        if args[:3] == ["git", "status", "--porcelain"]:
            return 0, " M jobs/optimized.py\n"
        if args[:2] == ["git", "rev-parse"]:
            return 0, "abc123\n"
        return 0, "pytest ok"

    monkeypatch.setattr(system_optimizer, "_dirty", lambda root: False)
    monkeypatch.setattr(system_optimizer, "_context", lambda settings, store: "context")
    monkeypatch.setattr(system_optimizer, "_apply", lambda root, text: True)
    monkeypatch.setattr(system_optimizer, "_command", command)
    monkeypatch.setattr(system_optimizer, "verify", lambda root: [])
    monkeypatch.setattr(system_optimizer, "git_commit", lambda paths, message: calls.append((paths, message)) or True)
    monkeypatch.setattr(system_optimizer, "git_push", lambda: True)
    settings = SimpleNamespace(root=Path(tmp_path))
    result = system_optimizer.run_system_optimization(settings, object(), object(), llm=FakeLLM())
    assert result["status"] == "committed"
    assert result["commit"] == "abc123"
    assert result["pushed"] is True
    assert calls and calls[0][0] == ["jobs/optimized.py"]
