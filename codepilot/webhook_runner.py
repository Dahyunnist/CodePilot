"""Run queued tasks in disposable Git worktrees and networkless CodePilot test containers."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Any

from .pr_artifact import MockGitHubAPIClient, build_pr_summary

_WORKTREE_LOCKS: dict[str, threading.RLock] = {}
_WORKTREE_LOCKS_GUARD = threading.Lock()


def _worktree_lock(source: Path) -> threading.RLock:
    key = str(source.resolve()).casefold()
    with _WORKTREE_LOCKS_GUARD:
        return _WORKTREE_LOCKS.setdefault(key, threading.RLock())


class GitWorktreeManager:
    def __init__(self, source: Path, root: Path):
        self.source = source.resolve(strict=True)
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = _worktree_lock(self.source)

    def create(self, task_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{32}", task_id):
            raise ValueError("invalid task identity")
        path = self.root / task_id
        if path.exists():
            raise ValueError("task worktree already exists")
        base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.source, capture_output=True,
                              text=True, timeout=10, check=True).stdout.strip()
        with self._lock:
            GitHubTaskRunner._git(self.source, "worktree", "add", "--detach", str(path), base)
        return path

    def remove(self, task_id: str) -> None:
        if not re.fullmatch(r"[a-f0-9]{32}", task_id):
            raise ValueError("invalid task identity")
        path = self.root / task_id
        if path.exists():
            with self._lock:
                GitHubTaskRunner._git(self.source, "worktree", "remove", "--force", str(path))
                GitHubTaskRunner._git(self.source, "worktree", "prune")


class GitHubTaskRunner:
    def __init__(self, repositories: dict[str, Path], *, test_commands: dict[str, str],
                 workspace_root: Path, reports_root: Path, docker_image: str = "codepilot-runner:0.1",
                 timeout_seconds: int = 1800, github_client: MockGitHubAPIClient | None = None):
        if set(repositories) != set(test_commands):
            raise ValueError("every allowlisted repository needs a fixed test command")
        self.repositories = {name: path.resolve(strict=True) for name, path in repositories.items()}
        self.test_commands = dict(test_commands)
        self.workspace_root = workspace_root.resolve()
        self.reports_root = reports_root.resolve()
        self.docker_image = docker_image
        self.timeout_seconds = timeout_seconds
        self.github_client = github_client

    @staticmethod
    def _git(repo: Path, *args: str) -> None:
        result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                                timeout=30, check=False)
        if result.returncode:
            detail = result.stderr.strip()[:300]
            raise RuntimeError("isolated Git worktree operation failed" + (f": {detail}" if detail else ""))

    def decide(self, store, task_id: str, *, approved: bool) -> dict[str, Any]:
        """Trusted local operator entry. Never accept approval from webhook text."""
        from .run_graph import resume_durable_run
        from .workspace import WorkspaceManager

        if type(approved) is not bool or not re.fullmatch(r"[a-f0-9]{32}", task_id):
            raise ValueError("invalid decision")
        task = store.claim_approval(task_id)
        artifacts = self.reports_root / "webhook-tasks" / task_id
        manager = GitWorktreeManager(self.repositories[task["repository"]], self.workspace_root)
        workspace = manager.root / task_id

        def no_model(*args):
            raise RuntimeError("approval cannot restart execution")

        state = resume_durable_run(database=artifacts / "run-state.sqlite",
                                   manager=WorkspaceManager(artifacts / "agent-workspaces"),
                                   agent_factory=no_model, run_id=task["result"]["run_id"],
                                   approved=approved)
        result = {"status": state["delivery"]}
        if state["delivery"] == "applied":
            report = state["result"]
            test = report["test_result"]
            summary = build_pr_summary(
                workspace, task_id=task_id, instruction=task["instruction"],
                exit_code=test["exit_code"] if test["ok"] else None, cli_exit_code=0,
                elapsed_ms=report["elapsed_ms"], token_count=report["tokens"],
                github_client=self.github_client, output_dir=artifacts)
            result.update(status=summary["status"], diff_sha256=summary["diff_sha256"])
        store.finish_approval(task_id, result)
        manager.remove(task_id)
        return result

    def __call__(self, task: dict[str, Any]) -> dict[str, Any]:
        repo_name = task["repository"]
        source = self.repositories.get(repo_name)
        if source is None:
            raise ValueError("repository is not allowlisted")
        task_id = task["task_id"]
        if not re.fullmatch(r"[a-f0-9]{32}", task_id):
            raise ValueError("invalid task identity")
        manager = GitWorktreeManager(source, self.workspace_root)
        artifacts = self.reports_root / "webhook-tasks" / task_id
        artifacts.mkdir(parents=True, exist_ok=False)
        start = uuid.uuid4().hex
        preserve = False
        workspace: Path | None = None
        try:
            workspace = manager.create(task_id)
            result_path = artifacts / "cli-result.json"
            command = [sys.executable, "-m", "codepilot", "run", "--repo", str(workspace),
                       "--task", task["instruction"], "--test-command", self.test_commands[repo_name],
                       "--execution", "docker", "--docker-image", self.docker_image,
                       "--workspace-root", str(artifacts / "agent-workspaces"),
                       "--reports-root", str(artifacts), "--state-db", str(artifacts / "run-state.sqlite"),
                       "--result-json", str(result_path),
                       "--max-steps", "12", "--max-elapsed", "300", "--max-tokens", "64000",
                       "--apply-to-repo"]
            runner_environment = os.environ.copy()
            runner_environment["CODEPILOT_WARM_SANDBOX_POOL"] = "1"
            process = subprocess.run(command, cwd=source, env=runner_environment,
                                     capture_output=True, text=True,
                                     encoding="utf-8", errors="replace", timeout=self.timeout_seconds,
                                     check=False)
            try:
                run_report = json.loads(result_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                run_report = None
            if process.returncode == 3:
                preserve = True
                run_id = run_report.get("run_id") if isinstance(run_report, dict) else None
                if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
                    raise ValueError("missing approval run ID")
                return {"status": "needs_approval", "run_id": run_id, "cli_exit_code": 3}
            test_result = run_report.get("test") if isinstance(run_report, dict) else None
            test_exit_code = (test_result.get("exit_code")
                              if isinstance(test_result, dict) else None)
            elapsed_ms = run_report.get("elapsed_ms") if isinstance(run_report, dict) else None
            token_count = run_report.get("tokens") if isinstance(run_report, dict) else None
            summary = build_pr_summary(
                workspace, task_id=task_id, instruction=task["instruction"],
                exit_code=test_exit_code if isinstance(test_exit_code, int) and not isinstance(test_exit_code, bool) else None,
                elapsed_ms=elapsed_ms if isinstance(elapsed_ms, int) and not isinstance(elapsed_ms, bool) else None,
                token_count=token_count if isinstance(token_count, int) and not isinstance(token_count, bool) else None,
                cli_exit_code=process.returncode,
                run_report=run_report,
                github_client=self.github_client,
                output_dir=artifacts,
            )
            return {"status": summary["status"], "artifact_dir": str(artifacts),
                    "test_exit_code": summary["test_exit_code"], "changed_file_count": len(summary["changed_files"]),
                    "diff_sha256": summary["diff_sha256"], "cli_exit_code": process.returncode,
                    "task_nonce": start}
        except subprocess.TimeoutExpired:
            if workspace is None:
                return {"status": "timeout", "artifact_dir": str(artifacts), "cli_exit_code": 124}
            build_pr_summary(workspace, task_id=task_id, instruction=task["instruction"],
                             exit_code=None, cli_exit_code=124,
                             github_client=self.github_client, output_dir=artifacts)
            return {"status": "timeout", "artifact_dir": str(artifacts), "cli_exit_code": 124}
        finally:
            if not preserve:
                manager.remove(task_id)
