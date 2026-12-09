"""Build a review-only PR summary and mock submission receipt."""

from __future__ import annotations

import ast
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=20, check=False)
    if result.returncode:
        raise RuntimeError("git diff inspection failed")
    return result.stdout


def _worktree_changes(repo: Path) -> tuple[list[str], str, str]:
    """Capture tracked, staged, unstaged, and untracked changes without touching the index."""
    head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=repo,
                          capture_output=True, text=True, timeout=10, check=False)
    if head.returncode == 0:
        tracked_names = _git(repo, "diff", "HEAD", "--name-only", "--no-ext-diff").splitlines()
        tracked_patch = _git(repo, "diff", "HEAD", "--no-ext-diff", "--binary", "--unified=0")
        diffstat = _git(repo, "diff", "HEAD", "--stat", "--no-ext-diff").strip()
    else:
        staged_names = _git(repo, "diff", "--cached", "--name-only", "--no-ext-diff").splitlines()
        unstaged_names = _git(repo, "diff", "--name-only", "--no-ext-diff").splitlines()
        staged_patch = _git(repo, "diff", "--cached", "--no-ext-diff", "--binary", "--unified=0")
        unstaged_patch = _git(repo, "diff", "--no-ext-diff", "--binary", "--unified=0")
        tracked_names = list(dict.fromkeys([*staged_names, *unstaged_names]))
        tracked_patch = "\n".join(part for part in (staged_patch, unstaged_patch) if part)
        diffstat = "\n".join(part for part in (
            _git(repo, "diff", "--cached", "--stat", "--no-ext-diff").strip(),
            _git(repo, "diff", "--stat", "--no-ext-diff").strip()) if part)
    untracked_result = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard", "-z"], cwd=repo,
        capture_output=True, check=False, timeout=20)
    if untracked_result.returncode:
        raise RuntimeError("git untracked-file inspection failed")
    untracked_names = [name.decode("utf-8", errors="surrogateescape")
                       for name in untracked_result.stdout.split(b"\0") if name]
    patches = [tracked_patch] if tracked_patch else []
    for name in untracked_names:
        result = subprocess.run(
            ["git", "diff", "--no-index", "--binary", "--no-ext-diff", "--unified=0",
             "--", "/dev/null", name], cwd=repo, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=20, check=False)
        if result.returncode not in (0, 1):
            raise RuntimeError("git untracked-file diff failed")
        if result.stdout:
            patches.append(result.stdout)
    names = list(dict.fromkeys([*tracked_names, *untracked_names]))
    if untracked_names:
        untracked_summary = "Untracked files: " + ", ".join(untracked_names)
        diffstat = "\n".join(part for part in (diffstat, untracked_summary) if part)
    return names, diffstat, "\n".join(patch for patch in patches if patch)


def _changed_symbols(repo: Path, files: list[str]) -> list[str]:
    symbols: set[str] = set()
    for name in files:
        if not name.endswith(".py"):
            continue
        path = repo / name
        if not path.is_file():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeError):
            continue
        symbols.update(node.name for node in tree.body
                       if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
    return sorted(symbols)


def _changed_ast_impact(repo: Path, files: list[str]) -> list[str]:
    """Return changed top-level Python definitions, qualified by file path."""
    impact: set[str] = set()
    for name in files:
        if not name.endswith(".py"):
            continue
        current_path = repo / name
        if current_path.is_symlink():
            continue
        try:
            current_source = current_path.read_text(encoding="utf-8") if current_path.is_file() else ""
        except (OSError, UnicodeError):
            continue

        base = subprocess.run(
            ["git", "show", f"HEAD:{name}"], cwd=repo, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=20, check=False)
        base_source = base.stdout if base.returncode == 0 else ""
        try:
            before_tree = ast.parse(base_source)
            after_tree = ast.parse(current_source)
        except SyntaxError:
            continue

        def definitions(tree: ast.Module) -> dict[str, str]:
            return {
                node.name: ast.dump(node, include_attributes=False)
                for node in tree.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            }

        before = definitions(before_tree)
        after = definitions(after_tree)
        for symbol in before.keys() | after.keys():
            if before.get(symbol) != after.get(symbol):
                impact.add(f"{name}:{symbol}")
    return sorted(impact)


def _root_cause_from_report(run_report: dict[str, Any] | None) -> str:
    """Accept only a structured root_cause string; never infer it from free text."""
    if not isinstance(run_report, dict):
        return "not_recorded"
    value = run_report.get("root_cause")
    if not isinstance(value, str) or not value.strip():
        return "not_recorded"
    return value.strip()[:500]


class MockGitHubAPIClient:
    """Local dry-run adapter; mirrors PR creation without external API access."""

    def create_pull_request(self, *, title: str, body: str) -> dict[str, Any]:
        return {
            "provider": "mock_github",
            "dry_run": True,
            "external_api_calls": 0,
            "external_writes": 0,
            "pr_title": title,
            "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
            "status": "prepared",
        }


def build_pr_summary(repo: Path, *, task_id: str, instruction: str, exit_code: int | None,
                     elapsed_ms: int | None = None, token_count: int | None = None,
                     cli_exit_code: int | None = None,
                     run_report: dict[str, Any] | None = None,
                     github_client: MockGitHubAPIClient | None = None,
                     output_dir: Path) -> dict[str, Any]:
    repo = repo.resolve(strict=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    changed, diffstat, patch = _worktree_changes(repo)
    patch_path = output_dir / "changes.patch"
    patch_path.write_text(patch, encoding="utf-8", newline="")
    summary = {
        "task_id": task_id,
        "status": "ready_for_review" if exit_code == 0 and cli_exit_code in (None, 0) and bool(changed)
        else "not_ready",
        "root_cause": _root_cause_from_report(run_report),
        "agent_diagnosis": (" ".join(str(run_report.get("agent_diagnosis", "")).split())[:1000]
                            if isinstance(run_report, dict) else ""),
        "changed_files": changed,
        "ast_top_level_symbols": _changed_symbols(repo, changed),
        "ast_impact": _changed_ast_impact(repo, changed),
        "diff_summary": diffstat.strip(),
        "diff_sha256": hashlib.sha256(patch.encode("utf-8")).hexdigest(),
        "patch_artifact": patch_path.name,
        "test_exit_code": exit_code,
        "cli_exit_code": cli_exit_code,
        "token_count": token_count,
        "elapsed_ms": elapsed_ms,
        "risk": "No automatic merge. Review diff and test environment before creating a real PR.",
    }
    task_hash = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
    markdown = [f"# CodePilot PR Summary: {task_id}", "", f"- Status: {summary['status']}",
                f"- Task reference: SHA-256 `{task_hash}` ({len(instruction)} characters; content omitted)",
                f"- Root cause: {summary['root_cause']}",
                f"- Agent diagnosis (unverified): {summary['agent_diagnosis'] or 'not recorded'}",
                f"- Files: {', '.join(changed) or 'none'}",
                f"- AST impact (changed top-level definitions): {', '.join(summary['ast_impact']) or 'none'}",
                f"- Docker test exit code: {exit_code if exit_code is not None else 'not recorded'}",
                f"- Agent CLI exit code: {cli_exit_code if cli_exit_code is not None else 'not recorded'}",
                f"- Tokens: {token_count if token_count is not None else 'not recorded'}",
                f"- Elapsed ms: {elapsed_ms if elapsed_ms is not None else 'not recorded'}",
                f"- Diff SHA-256: {summary['diff_sha256']}", "", "## Diff summary", "",
                diffstat.strip() or "No diff", "", f"Full patch: `{patch_path.name}`",
                "", "## Risk", "", summary["risk"], ""]
    (output_dir / "PR_SUMMARY.md").write_text("\n".join(markdown), encoding="utf-8")
    client = github_client or MockGitHubAPIClient()
    receipt = client.create_pull_request(title=f"CodePilot task {task_id}", body="\n".join(markdown))
    if not isinstance(receipt, dict):
        raise TypeError("GitHub API client must return a receipt object")
    (output_dir / "pr-dry-run.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return summary
