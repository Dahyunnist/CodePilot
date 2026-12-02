"""Run CodePilot Agent on local synthetic CP12 fixtures with a scripted oracle.

This is a no-network harness. It exercises the real Agent and tool registry,
but its scripted provider reads local manual gold, so results are not model
accuracy and must not be reported as such.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from codepilot.agent import Agent
from codepilot.schemas import ModelReply, Task, ToolCall
from codepilot.tools.registry import ToolRegistry
from codepilot.workspace import WorkspaceManager

DATASET = ROOT / "evals/synthetic_cp12"
MANIFEST = DATASET / "manifest.json"
GOLD_ROOT = DATASET / "private_gold"
_FIXTURE_ID = re.compile(r"^synthetic-[0-9]{2}-[a-z0-9-]+$")


class PreflightFailure(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_input(relative: object) -> Path:
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ValueError("fixture path is invalid")
    if ".." in Path(relative).parts:
        raise ValueError("fixture path escapes dataset")
    target = (DATASET / relative).resolve(strict=True)
    if DATASET.resolve() not in target.parents:
        raise ValueError("fixture path escapes dataset")
    return target


def _manifest() -> tuple[dict, str]:
    try:
        raw = MANIFEST.read_bytes()
    except FileNotFoundError as exc:
        raise PreflightFailure("manifest_missing") from exc
    except OSError as exc:
        raise PreflightFailure("manifest_unreadable") from exc
    try:
        manifest = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise PreflightFailure("manifest_invalid") from exc
    rows = manifest.get("fixtures")
    if (manifest.get("synthetic_only") is not True or manifest.get("blind") is not False
            or manifest.get("fixture_count") != 12 or not isinstance(rows, list) or len(rows) != 12):
        raise PreflightFailure("manifest_contract_invalid")
    ids = [row.get("fixture_id") for row in rows if isinstance(row, dict)]
    if len(ids) != 12 or len(set(ids)) != 12 or any(not _FIXTURE_ID.fullmatch(str(i)) for i in ids):
        raise PreflightFailure("fixture_ids_invalid")
    for row in rows:
        for path_key, hash_key in (("issue_path", "issue_sha256"), ("source_path", "source_sha256"),
                                   ("tests_path", "tests_sha256")):
            try:
                target = _safe_input(row.get(path_key))
            except FileNotFoundError as exc:
                raise PreflightFailure("fixture_input_missing") from exc
            except (OSError, ValueError) as exc:
                raise PreflightFailure("fixture_path_invalid") from exc
            try:
                raw_input = target.read_bytes()
            except OSError as exc:
                raise PreflightFailure("fixture_input_unreadable") from exc
            if _sha(raw_input) != row.get(hash_key):
                raise PreflightFailure("fixture_input_hash_mismatch")
    return manifest, _sha(raw)


class _ScriptedOracle:
    """Fixed tool-call sequence; complete() never opens a network connection."""

    def __init__(self, fixture_id: str, source_text: str, oracle_text: str):
        match = re.search(r"^def\s+([A-Za-z_]\w*)\s*\(", source_text, re.MULTILINE)
        if not match:
            raise ValueError(f"fixture has no top-level function: {fixture_id}")
        self.calls = 0
        self.replies = [
            ModelReply(tool_calls=[ToolCall(id="search", name="search_code", arguments={
                "query": f"def {match.group(1)}", "path": "."})]),
            ModelReply(tool_calls=[ToolCall(id="read", name="read_file", arguments={
                "path": "solution.py", "reason": "核对失败测试对应的实现。"})]),
            ModelReply(tool_calls=[ToolCall(id="baseline", name="run_tests", arguments={})]),
            ModelReply(tool_calls=[ToolCall(id="patch", name="apply_patch", arguments={
                "path": "solution.py", "old_text": source_text, "new_text": oracle_text})]),
            ModelReply(tool_calls=[ToolCall(id="verify", name="run_tests", arguments={})]),
            ModelReply(tool_calls=[ToolCall(id="diff", name="git_diff", arguments={})]),
            ModelReply(text="本地脚本式 oracle 已完成修复校准；这不是模型评测。"),
        ]

    def complete(self, messages, tools=(), *, max_completion_tokens=None):
        if not tools:
            raise RuntimeError("Agent did not provide tool schemas")
        self.calls += 1
        try:
            return self.replies.pop(0)
        except IndexError as exc:
            raise RuntimeError("scripted oracle call budget exceeded") from exc


def _run_tests(repo: Path) -> int:
    env = os.environ.copy()
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "--rootdir", str(repo), "-q", "-p",
         "no:cacheprovider", "tests"],
        cwd=repo, env=env, capture_output=True, text=True, timeout=45, check=False,
    )
    return completed.returncode


def run(output: Path) -> dict:
    try:
        manifest, manifest_sha = _manifest()
        oracles = {}
        for record in manifest["fixtures"]:
            fixture_id = record["fixture_id"]
            gold = GOLD_ROOT / fixture_id / "solution.py"
            if gold.is_symlink() or not gold.is_file():
                raise PreflightFailure("manual_oracle_missing")
            try:
                oracle = gold.read_text(encoding="utf-8")
                source = _safe_input(record["source_path"]).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise PreflightFailure("manual_oracle_unreadable") from exc
            if not oracle.strip() or oracle == source:
                raise PreflightFailure("manual_oracle_invalid")
            oracles[fixture_id] = oracle
    except PreflightFailure as exc:
        report = {
            "schema_version": 1,
            "suite_id": "codepilot-cp12-agent-scripted-oracle-v1",
            "status": "blocked",
            "blocker_code": exc.code,
            "evidence_kind": "scripted_oracle",
            "synthetic_only": True,
            "blind": False,
            "fixture_count": 0,
            "cases": [],
            "model_calls": 0,
            "network_calls": 0,
            "real_model_metrics": None,
            "cost_usd": None,
            "sample_boundary": "No fixture execution occurred because local preflight was blocked.",
        }
        if output.exists():
            raise FileExistsError(f"refusing to overwrite report: {output}")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return report
    root_temp = ROOT / ".tmp"
    root_temp.mkdir(exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(prefix="cp12-agent-mock-", dir=root_temp) as temp_name:
        run_root = Path(temp_name).resolve()
        for record in manifest["fixtures"]:
            fixture_id = record["fixture_id"]
            public_root = _safe_input(record["source_path"]).parent
            source = _safe_input(record["source_path"]).read_text(encoding="utf-8")
            tests = _safe_input(record["tests_path"])
            issue = _safe_input(record["issue_path"]).read_text(encoding="utf-8")
            oracle = oracles[fixture_id]

            repo = run_root / f"repo-{fixture_id}"
            shutil.copytree(public_root, repo)
            tests_dir = repo / "tests"
            tests_dir.mkdir(exist_ok=True)
            shutil.copy2(tests, tests_dir / "test_issue.py")
            baseline = _run_tests(repo)
            init = subprocess.run(["git", "init", "-q"], cwd=repo, check=False)
            if init.returncode:
                raise RuntimeError(f"git init failed: {fixture_id}")
            for args in (("user.email", "cp12@example.invalid"), ("user.name", "CP12 synthetic")):
                subprocess.run(["git", "config", *args], cwd=repo, check=True,
                               capture_output=True, text=True, timeout=10)
            subprocess.run(["git", "add", "."], cwd=repo, check=True,
                           capture_output=True, text=True, timeout=10)
            subprocess.run(["git", "commit", "-q", "-m", "synthetic fixture baseline"], cwd=repo,
                           check=True, capture_output=True, text=True, timeout=10)

            workspace_root = run_root / "workspaces"
            workspace = WorkspaceManager(workspace_root).prepare(repo, fixture_id)
            test_command = [sys.executable, "-m", "pytest", "--rootdir", str(workspace.path),
                            "-q", "-p", "no:cacheprovider", "tests"]
            task = Task(repo_path=workspace.path,
                        instruction=f"{issue}\n请修复该合成仓库并运行测试。",
                        test_command=test_command, skill_id="pytest-failure-triage",
                        max_steps=10, max_test_attempts=3, max_elapsed_seconds=180,
                        max_total_tokens=12000)
            provider = _ScriptedOracle(fixture_id, source, oracle)
            tools = ToolRegistry(workspace.path, test_command, test_timeout_seconds=45,
                                 execution_mode="host", host_tests_approved=True)
            result = Agent(provider, tools, run_id=fixture_id).run(task)
            actual_patch_sha = _sha(result.diff.encode("utf-8")) if result.diff else None
            verified = bool(result.status == "success" and result.test_result and result.test_result.ok)
            rows.append({
                "fixture_id": fixture_id,
                "category": record["category"],
                "input_sha256": {"issue": record["issue_sha256"],
                                 "source": record["source_sha256"],
                                 "tests": record["tests_sha256"]},
                "baseline_exit_code": baseline,
                "scripted_oracle_agent_status": result.status,
                "scripted_oracle_tests_passed": bool(result.test_result and result.test_result.ok),
                "failure_type": result.failure_type,
                "failure_summary": (result.error or "")[:300],
                "test_exit_code": result.test_result.exit_code if result.test_result else None,
                "test_error_summary": ((result.test_result.stderr or result.test_result.stdout)[:2500]
                                       if result.test_result else "missing test result"),
                "scripted_provider_calls": provider.calls,
                "patch_sha256": actual_patch_sha,
                "verified": verified,
            })

    report = {
        "schema_version": 1,
        "suite_id": manifest["suite_id"],
        "status": "completed",
        "manifest_sha256": manifest_sha,
        "evidence_kind": "scripted_oracle",
        "synthetic_only": True,
        "blind": False,
        "fixture_count": len(rows),
        "baseline_failures": sum(row["baseline_exit_code"] != 0 for row in rows),
        "scripted_oracle_agent_passes": sum(row["verified"] for row in rows),
        "model_calls": 0,
        "network_calls": 0,
        "real_model_metrics": None,
        "cost_usd": None,
        "cases": rows,
        "sample_boundary": "12 public synthetic fixtures; local manually authored oracle drives a scripted provider; not blind and not model accuracy.",
    }
    if output.exists():
        raise FileExistsError(f"refusing to overwrite report: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "reports/cp12-agent-scripted-oracle-2026-12-01.json")
    args = parser.parse_args()
    report = run(args.output.resolve())
    print(json.dumps({key: report.get(key) for key in (
        "suite_id", "status", "blocker_code", "evidence_kind", "fixture_count", "baseline_failures",
        "scripted_oracle_agent_passes", "model_calls", "network_calls", "real_model_metrics")},
        ensure_ascii=False))
    if report["status"] == "blocked":
        return 2
    return 0 if report["fixture_count"] == 12 else 1


if __name__ == "__main__":
    raise SystemExit(main())
