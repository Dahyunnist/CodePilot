"""Strict offline acceptance checks for five SWE-bench materializations."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any


EXPECTED_SAMPLE_COUNT = 5
EXPECTED_DATASET = "SWE-bench/SWE-bench_Lite"
EXPECTED_DATASET_REVISION = "SWE-bench/SWE-bench_Lite:test"
EXPECTED_SPLIT = "test"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA = re.compile(r"^[0-9a-f]{40}$")
_IMAGE_DIGEST = re.compile(r"^swebench/[^\s@]+@sha256:[0-9a-f]{64}$")
_FORBIDDEN_CONTENT_KEYS = {
    "gold_patch",
    "hidden_test_patch",
    "hidden_test_patch_content",
    "gold_patch_content",
    "prompt",
    "issue_body",
}


def _contains_forbidden_content(value: Any) -> bool:
    if isinstance(value, dict):
        return any(
            key in _FORBIDDEN_CONTENT_KEYS or _contains_forbidden_content(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_forbidden_content(item) for item in value)
    return False


def validate_materialization(manifest: dict[str, Any]) -> dict[str, Any]:
    """Return blocked until exactly five rows carry every reproducibility proof."""
    blockers: list[str] = []
    if _contains_forbidden_content(manifest):
        blockers.append("payload_fields_forbidden")
    samples = manifest.get("samples")
    if not isinstance(samples, list) or len(samples) != EXPECTED_SAMPLE_COUNT:
        actual = len(samples) if isinstance(samples, list) else 0
        blockers.append(
            f"sample_count:{actual}; expected:{EXPECTED_SAMPLE_COUNT}"
        )
        samples = samples if isinstance(samples, list) else []

    if manifest.get("dataset") != EXPECTED_DATASET:
        blockers.append("dataset_source:missing_or_unexpected")
    if manifest.get("dataset_revision") != EXPECTED_DATASET_REVISION:
        blockers.append("dataset_revision:missing_or_unexpected")
    if manifest.get("split") != EXPECTED_SPLIT:
        blockers.append("dataset_split:missing_or_unexpected")
    if not _SHA256.fullmatch(str(manifest.get("dataset_sha256", ""))):
        blockers.append("dataset_sha256:missing_or_invalid")

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, sample in enumerate(samples):
        if not isinstance(sample, dict):
            blockers.append(f"sample[{index}]:not_an_object")
            continue
        raw_task_id = sample.get("task_id")
        has_task_id = isinstance(raw_task_id, str) and bool(raw_task_id.strip())
        task_id = raw_task_id.strip() if has_task_id else f"sample[{index}]"
        row_blockers: list[str] = []
        if not has_task_id:
            row_blockers.append("task_id:missing_or_invalid")
        if task_id in seen:
            row_blockers.append("duplicate_task_id")
        seen.add(task_id)
        if not _GIT_SHA.fullmatch(str(sample.get("base_commit", ""))):
            row_blockers.append("base_commit:missing_or_invalid")
        if not _SHA256.fullmatch(str(sample.get("snapshot_sha256", ""))):
            row_blockers.append("snapshot_sha256:missing_or_invalid")
        if not _SHA256.fullmatch(str(sample.get("visible_tests_sha256", ""))):
            row_blockers.append("visible_tests_sha256:missing_or_invalid")
        if not _SHA256.fullmatch(str(sample.get("hidden_test_patch_sha256", ""))):
            row_blockers.append("hidden_test_patch_sha256:missing_or_invalid")
        image_digest = sample.get("docker_image_digest", "")
        if not isinstance(image_digest, str) or not _IMAGE_DIGEST.fullmatch(image_digest):
            row_blockers.append("docker_image_digest:missing_or_unpinned")
        if sample.get("local_image_cached") is not True:
            row_blockers.append("local_image_cache:missing")
        elif sample.get("observed_local_image_digest") != image_digest:
            row_blockers.append("local_image_digest:mismatch")
        runtime = sample.get("runtime")
        if not isinstance(runtime, dict) or not runtime.get("python"):
            row_blockers.append("runtime_python:missing")
        if (
            not isinstance(runtime, dict)
            or not isinstance(runtime.get("timeout_seconds"), int)
            or isinstance(runtime["timeout_seconds"], bool)
            or runtime["timeout_seconds"] <= 0
        ):
            row_blockers.append("runtime_timeout_seconds:missing_or_invalid")
        if sample.get("hidden_test_scope") != "independent_verification_only":
            row_blockers.append("hidden_test_scope:not_isolated")
        if sample.get("agent_workspace_has_hidden_tests") is not False:
            row_blockers.append("hidden_tests_may_enter_agent_workspace")
        leaked = _FORBIDDEN_CONTENT_KEYS.intersection(sample)
        if leaked:
            row_blockers.append("payload_fields_forbidden")
        if row_blockers:
            blockers.extend(f"{task_id}:{reason}" for reason in row_blockers)
        rows.append({"task_id": task_id, "status": "blocked" if row_blockers else "ready"})

    return {
        "status": "blocked" if blockers else "ready",
        "sample_count": len(samples),
        "ready_count": sum(row["status"] == "ready" for row in rows),
        "blocked_count": sum(row["status"] == "blocked" for row in rows),
        "samples": rows,
        "blockers": blockers,
        "model_calls": 0,
        "downloads": 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    result = validate_materialization(manifest)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "ready" else 2


if __name__ == "__main__":
    raise SystemExit(main())
