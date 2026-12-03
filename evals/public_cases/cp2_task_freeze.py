"""Offline preflight for a 15–20 task CP-2 public-task freeze candidate."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA = re.compile(r"^[0-9a-f]{40}$")
_MIN_TASKS = 15
_MAX_TASKS = 20
_SOURCE_TASK_FIELDS = (
    "task_id",
    "repository",
    "license",
    "base_commit",
    "pull_request_url",
    "problem_statement_sha256",
    "docker_image_tag",
    "visible_tests_sha256",
)
_TASK_FIELDS = frozenset({
    *_SOURCE_TASK_FIELDS,
    "license_source_url",
    "license_source_sha256",
    "base_commit_verified",
    "problem_statement_source_url",
    "problem_statement_materialized",
    "task_source_sha256",
})
_MANIFEST_FIELDS = frozenset({
    "schema_version",
    "kind",
    "dataset",
    "dataset_revision",
    "split",
    "dataset_sha256",
    "dataset_source_sha256",
    "source_manifest_sha256",
    "source_projection_sha256",
    "swebench_code_revision",
    "target_min_tasks",
    "target_max_tasks",
    "tasks",
    "manifest_sha256",
})


def _canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _source_projection(source: Any) -> dict[str, Any] | None:
    """Project only public identity metadata; omit hidden/gold fields entirely."""
    if not isinstance(source, dict) or not isinstance(source.get("samples"), list):
        return None
    tasks: list[dict[str, Any]] = []
    for sample in source["samples"]:
        if not isinstance(sample, dict):
            return None
        tasks.append({field: sample.get(field) for field in _SOURCE_TASK_FIELDS})
    return {
        "dataset": source.get("dataset"),
        "dataset_revision": source.get("dataset_revision"),
        "dataset_source_sha256": source.get("dataset_source_sha256"),
        "dataset_sha256": source.get("dataset_sha256"),
        "source_manifest_sha256": source.get("source_manifest_sha256"),
        "swebench_code_revision": source.get("swebench_code_revision"),
        "split": source.get("split"),
        "tasks": tasks,
    }


def _task_source_sha256(task: dict[str, Any]) -> str:
    return _canonical_sha256(
        {key: value for key, value in task.items() if key != "task_source_sha256"}
    )


def _manifest_sha256(manifest: dict[str, Any]) -> str:
    return _canonical_sha256(
        {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    )


def build_candidate_manifest(source: dict[str, Any]) -> dict[str, Any]:
    """Build from public source metadata, leaving every unverified artifact null."""
    projection = _source_projection(source)
    if projection is None:
        raise ValueError("source materialization must contain object task rows")

    tasks: list[dict[str, Any]] = []
    for source_task in projection["tasks"]:
        task = {
            **source_task,
            "license_source_url": None,
            "license_source_sha256": None,
            "base_commit_verified": False,
            "problem_statement_source_url": None,
            "problem_statement_materialized": False,
            "task_source_sha256": "",
        }
        task["task_source_sha256"] = _task_source_sha256(task)
        tasks.append(task)

    manifest = {
        "schema_version": 1,
        "kind": "cp2_public_task_freeze_candidate",
        "dataset": projection["dataset"],
        "dataset_revision": projection["dataset_revision"],
        "split": projection["split"],
        "dataset_sha256": projection["dataset_sha256"],
        "dataset_source_sha256": projection["dataset_source_sha256"],
        "source_manifest_sha256": projection["source_manifest_sha256"],
        "source_projection_sha256": _canonical_sha256(projection),
        "swebench_code_revision": projection["swebench_code_revision"],
        "target_min_tasks": _MIN_TASKS,
        "target_max_tasks": _MAX_TASKS,
        "tasks": tasks,
        "manifest_sha256": "",
    }
    manifest["manifest_sha256"] = _manifest_sha256(manifest)
    return manifest


def validate_task_freeze(
    manifest: Any, source_materialization: Any
) -> dict[str, Any]:
    """Return ready only when range, provenance, uniqueness, and artifacts verify."""
    blockers: list[str] = []
    if not isinstance(manifest, dict):
        return {
            "status": "blocked",
            "task_count": 0,
            "blockers": ["manifest:not_an_object"],
            "model_calls": 0,
            "downloads": 0,
        }

    if set(manifest) != _MANIFEST_FIELDS:
        blockers.append("manifest:fields_invalid")
    if type(manifest.get("schema_version")) is not int or manifest.get("schema_version") != 1:
        blockers.append("manifest:schema_version_invalid")
    if manifest.get("kind") != "cp2_public_task_freeze_candidate":
        blockers.append("manifest:kind_invalid")
    if manifest.get("manifest_sha256") != _manifest_sha256(manifest):
        blockers.append("manifest:sha256_mismatch")

    source_projection = _source_projection(source_materialization)
    if source_projection is None:
        blockers.append("source:materialization_invalid")
        source_tasks: dict[str, dict[str, Any]] = {}
    else:
        source_projection_sha256 = _canonical_sha256(source_projection)
        if manifest.get("source_projection_sha256") != source_projection_sha256:
            blockers.append("source:projection_sha256_mismatch")
        if any(
            manifest.get(field) != source_projection.get(source_field)
            for field, source_field in (
                ("dataset", "dataset"),
                ("dataset_revision", "dataset_revision"),
                ("split", "split"),
                ("dataset_sha256", "dataset_sha256"),
                ("dataset_source_sha256", "dataset_source_sha256"),
                ("source_manifest_sha256", "source_manifest_sha256"),
                ("swebench_code_revision", "swebench_code_revision"),
            )
        ):
            blockers.append("source:metadata_mismatch")
        source_tasks = {
            str(task.get("task_id")): task for task in source_projection["tasks"]
            if isinstance(task.get("task_id"), str)
        }
        if len(source_tasks) != len(source_projection["tasks"]):
            blockers.append("source:task_identity_invalid_or_duplicate")

    minimum = manifest.get("target_min_tasks")
    maximum = manifest.get("target_max_tasks")
    if type(minimum) is not int or type(maximum) is not int or (minimum, maximum) != (
        _MIN_TASKS,
        _MAX_TASKS,
    ):
        blockers.append("manifest:target_range_invalid")

    dataset_sha = manifest.get("dataset_sha256")
    if not isinstance(dataset_sha, str) or not _SHA256.fullmatch(dataset_sha):
        blockers.append("dataset:sha256_missing_or_invalid")
    for field in ("dataset_source_sha256", "source_manifest_sha256", "source_projection_sha256"):
        value = manifest.get(field)
        if not isinstance(value, str) or not _SHA256.fullmatch(value):
            blockers.append(f"source:{field}_missing_or_invalid")
    code_revision = manifest.get("swebench_code_revision")
    if not isinstance(code_revision, str) or not _GIT_SHA.fullmatch(code_revision):
        blockers.append("source:swebench_code_revision_missing_or_invalid")

    tasks = manifest.get("tasks")
    if not isinstance(tasks, list):
        tasks = []
        blockers.append("tasks:not_a_list")
    if len(tasks) < _MIN_TASKS:
        blockers.append("tasks:below_minimum_15")
    if len(tasks) > _MAX_TASKS:
        blockers.append("tasks:above_maximum_20")

    seen_task_ids: set[str] = set()
    seen_problem_hashes: set[str] = set()
    seen_pull_requests: set[str] = set()
    seen_record_hashes: set[str] = set()
    valid_task_ids: set[str] = set()
    for index, task in enumerate(tasks):
        prefix = f"task[{index}]"
        if not isinstance(task, dict):
            blockers.append(f"{prefix}:not_an_object")
            continue
        if set(task) != _TASK_FIELDS:
            blockers.append(f"{prefix}:fields_invalid")

        task_id = task.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            blockers.append(f"{prefix}:task_id_missing")
        elif task_id in seen_task_ids:
            blockers.append(f"{prefix}:duplicate_task_id")
        else:
            seen_task_ids.add(task_id)
            valid_task_ids.add(task_id)

        source_task = source_tasks.get(task_id) if isinstance(task_id, str) else None
        if source_task is None or any(
            task.get(field) != source_task.get(field) for field in _SOURCE_TASK_FIELDS
        ):
            blockers.append(f"{prefix}:source_record_mismatch")

        problem_hash = task.get("problem_statement_sha256")
        if not isinstance(problem_hash, str) or not _SHA256.fullmatch(problem_hash):
            blockers.append(f"{prefix}:problem_statement_sha256_missing_or_invalid")
        elif problem_hash in seen_problem_hashes:
            blockers.append(f"{prefix}:duplicate_problem_statement")
        else:
            seen_problem_hashes.add(problem_hash)

        pull_request_url = task.get("pull_request_url")
        if not isinstance(pull_request_url, str) or not pull_request_url.startswith(
            "https://github.com/"
        ):
            blockers.append(f"{prefix}:pull_request_source_missing_or_invalid")
        elif pull_request_url in seen_pull_requests:
            blockers.append(f"{prefix}:duplicate_pull_request")
        else:
            seen_pull_requests.add(pull_request_url)

        record_sha = task.get("task_source_sha256")
        if not isinstance(record_sha, str) or not _SHA256.fullmatch(record_sha):
            blockers.append(f"{prefix}:task_source_sha256_missing_or_invalid")
        elif record_sha != _task_source_sha256(task):
            blockers.append(f"{prefix}:task_source_sha256_mismatch")
        elif record_sha in seen_record_hashes:
            blockers.append(f"{prefix}:duplicate_task_source_record")
        else:
            seen_record_hashes.add(record_sha)

        license_value = task.get("license")
        if not isinstance(license_value, str) or not license_value.strip():
            blockers.append(f"{prefix}:license_missing")
        if (
            not isinstance(task.get("license_source_url"), str)
            or not task["license_source_url"].startswith("https://")
            or not isinstance(task.get("license_source_sha256"), str)
            or not _SHA256.fullmatch(task["license_source_sha256"])
        ):
            blockers.append(f"{prefix}:license_provenance_missing")

        base_commit = task.get("base_commit")
        if not isinstance(base_commit, str) or not _GIT_SHA.fullmatch(base_commit):
            blockers.append(f"{prefix}:base_commit_missing_or_invalid")
        if task.get("base_commit_verified") is not True:
            blockers.append(f"{prefix}:base_commit_unverified")

        if (
            not isinstance(task.get("problem_statement_source_url"), str)
            or not task["problem_statement_source_url"].startswith("https://")
            or task.get("problem_statement_materialized") is not True
        ):
            blockers.append(f"{prefix}:problem_statement_source_unverified")

        visible_hash = task.get("visible_tests_sha256")
        if not isinstance(visible_hash, str) or not _SHA256.fullmatch(visible_hash):
            blockers.append(f"{prefix}:visible_tests_sha256_missing_or_invalid")

        docker_tag = task.get("docker_image_tag")
        if not isinstance(docker_tag, str) or not docker_tag.startswith("swebench/"):
            blockers.append(f"{prefix}:docker_image_tag_missing_or_invalid")

    return {
        "status": "ready" if not blockers else "blocked",
        "task_count": len(tasks),
        "unique_task_id_count": len(valid_task_ids),
        "blockers": list(dict.fromkeys(blockers)),
        "model_calls": 0,
        "downloads": 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--source-manifest", type=Path, required=True)
    args = parser.parse_args()
    candidate = json.loads(args.candidate.read_text(encoding="utf-8"))
    source = json.loads(args.source_manifest.read_text(encoding="utf-8"))
    result = validate_task_freeze(candidate, source)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "ready" else 2


if __name__ == "__main__":
    raise SystemExit(main())
