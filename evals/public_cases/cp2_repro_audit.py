"""Audit reproducibility metadata without reading SWE-bench patch payloads."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any


LICENSES = {
    "django/django": "BSD-3-Clause",
    "pytest-dev/pytest": "MIT",
    "pydata/xarray": "Apache-2.0",
    "mwaskom/seaborn": "BSD-3-Clause",
    "scikit-learn/scikit-learn": "BSD-3-Clause",
}
SOURCE_FILES = (
    "evals/public_cases/freeze_swebench_lite.py",
    "evals/public_cases/prepare_swebench_lite.py",
    "evals/live_runner.py",
)
_IMAGE = re.compile(r"^swebench/sweb\.eval\.x86_64\.[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+$")
_SHA = re.compile(r"^[0-9a-f]{40}$")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def public_task_projection(task: dict[str, Any]) -> dict[str, Any]:
    """Keep public task identity only; omit every patch and hidden-test field."""
    repo = task.get("repo")
    image = task.get("docker_image")
    commit = task.get("base_commit")
    if repo not in LICENSES or task.get("license") != LICENSES[repo]:
        raise ValueError("repository license is absent or unaudited")
    if not isinstance(commit, str) or not _SHA.fullmatch(commit):
        raise ValueError("base commit must be a full lowercase Git SHA")
    if not isinstance(image, str) or not _IMAGE.fullmatch(image):
        raise ValueError("Docker image must be an expected SWE-bench tag")
    return {
        "task_id": task["task_id"],
        "repo": repo,
        "license": LICENSES[repo],
        "base_commit": commit,
        "issue_url": task.get("issue_url", ""),
        "pull_request_url": task.get("pull_request_url", ""),
        "problem_statement_sha256": task.get("problem_statement_sha256", ""),
        "docker_image_tag": image,
    }


def extract_public_visible_tests(source_path: Path) -> dict[str, dict[str, str]]:
    """Read only the literal VISIBLE_TESTS assignment; never import its module."""
    tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=source_path.name)
    values: dict[str, Any] | None = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "VISIBLE_TESTS"
            for target in node.targets
        ):
            values = ast.literal_eval(node.value)
            break
    if values is None:
        return {}
    return {
        task_id: {
            "path": relative_path,
            "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        }
        for task_id, (relative_path, source) in values.items()
    }


def docker_image_digest(image: str) -> str | None:
    result = subprocess.run(
        ["docker", "image", "inspect", image, "--format", "{{.Id}} {{json .RepoDigests}}"],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode:
        return None
    _, separator, digests_json = result.stdout.strip().partition(" ")
    if not separator:
        return None
    digests = json.loads(digests_json)
    prefix = image.rsplit(":", 1)[0] + "@sha256:"
    return next((value for value in digests if value.startswith(prefix)), None)


def docker_source_archive(image_digest: str, base_commit: str) -> str | None:
    if not _SHA.fullmatch(base_commit) or "@sha256:" not in image_digest:
        return None
    command = (
        f"git -C /testbed cat-file -e '{base_commit}^{{commit}}' && "
        f"git -C /testbed archive --format=tar '{base_commit}' | sha256sum"
    )
    result = subprocess.run(
        [
            "docker", "run", "--rm", "--network", "none", "--read-only",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--pids-limit", "64",
            "--memory", "1g", "--cpus", "1", "--entrypoint", "/bin/bash",
            image_digest, "-lc", command,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=180,
    )
    if result.returncode:
        return None
    match = re.search(r"^([0-9a-f]{64})\s+-\s*$", result.stdout, re.MULTILINE)
    return match.group(1) if match else None


def build_snapshot(
    source_manifest: Path,
    source_root: Path,
    source_commit: str,
    *,
    inspect_docker: bool,
) -> dict[str, Any]:
    manifest = json.loads(source_manifest.read_text(encoding="utf-8"))
    tasks = [public_task_projection(task) for task in manifest["tasks"]]
    if len(tasks) != manifest.get("task_count"):
        raise ValueError("task count does not match frozen metadata")
    if not _SHA.fullmatch(source_commit):
        raise ValueError("source commit must be a full Git SHA")

    source_hashes = {
        relative: sha256_file(source_root / relative)
        for relative in SOURCE_FILES
    }
    visible_tests = extract_public_visible_tests(
        source_root / "evals/public_cases/prepare_swebench_lite.py"
    )
    for task in tasks:
        digest = docker_image_digest(task["docker_image_tag"]) if inspect_docker else None
        task["docker_image_digest"] = digest
        task["base_commit_object_available"] = None
        task["source_archive_sha256"] = None
        if digest:
            archive_sha = docker_source_archive(digest, task["base_commit"])
            task["base_commit_object_available"] = archive_sha is not None
            task["source_archive_sha256"] = archive_sha

    gaps = [
        "原始 SWE-bench 数据未随安全发布树提供；不读取含 hidden/gold 补丁的数据，不能从冻结源重建清单。",
        "冻结清单没有 CP-2 每次运行的模型、Token/步数预算、运行时镜像 digest 或完整 run manifest。",
        "冻结清单只记录 FAIL_TO_PASS/PASS_TO_PASS 数量；除显式 pytest-5221 fixture 外，无法从安全投影重建可见测试节点。",
        "缺失的四个镜像没有本机 digest 与 base archive 证据。",
    ]
    return {
        "schema_version": 1,
        "benchmark": manifest["benchmark"],
        "dataset_revision": manifest["dataset_revision"],
        "dataset_source_sha256": manifest["dataset_source_sha256"],
        "frozen_manifest_sha256": sha256_file(source_manifest),
        "swebench_code_revision": manifest["swebench_code_revision"],
        "codepilot_source_commit": source_commit,
        "source_files_sha256": source_hashes,
        "visible_test_sources": visible_tests,
        "materializer_test_timeout_seconds": 120,
        "per_run_parameters": None,
        "tasks": tasks,
        "reproducibility_gaps": gaps,
        "model_calls": 0,
        "hidden_or_gold_payloads_read": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-manifest", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--skip-docker", action="store_true")
    args = parser.parse_args()
    snapshot = build_snapshot(
        args.source_manifest,
        args.source_root,
        args.source_commit,
        inspect_docker=not args.skip_docker,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"CP-2 public snapshot: {len(snapshot['tasks'])} tasks; "
        f"{sum(bool(task['source_archive_sha256']) for task in snapshot['tasks'])} base archives verified; "
        f"{len(snapshot['reproducibility_gaps'])} blockers"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
