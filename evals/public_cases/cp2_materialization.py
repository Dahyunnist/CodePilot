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
_MANIFEST_FIELDS = {
    "dataset", "dataset_revision", "dataset_sha256", "dataset_source_sha256",
    "source_manifest_sha256", "swebench_code_revision", "split",
    "materialization_status", "samples", "model_calls", "downloads",
}
_SAMPLE_FIELDS = {
    "task_id", "repository", "license", "base_commit", "pull_request_url",
    "problem_statement_sha256", "docker_image_tag", "docker_image_digest",
    "local_image_cached", "observed_local_image_digest", "snapshot_sha256",
    "visible_tests_sha256", "hidden_test_patch_sha256", "runtime",
    "hidden_test_scope", "agent_workspace_has_hidden_tests",
}
_RUNTIME_FIELDS = {"python", "timeout_seconds"}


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
    blocked_reasons: list[dict[str, Any]] = []

    def add_manifest_reason(
        field: str, reason: str, *, legacy_code: str | None = None
    ) -> None:
        code = f"{field}:{reason}"
        blockers.append(legacy_code or code)
        blocked_reasons.append(
            {"scope": "manifest", "field": field, "reason": reason, "code": code}
        )

    unknown_manifest_fields = set(manifest) - _MANIFEST_FIELDS
    if unknown_manifest_fields:
        add_manifest_reason("fields", "unknown_fields", legacy_code="manifest_fields:unknown")
    for counter in ("model_calls", "downloads"):
        if manifest.get(counter, 0) != 0:
            add_manifest_reason(counter, "must_be_zero")
    if _contains_forbidden_content(manifest):
        add_manifest_reason("payload", "fields_forbidden", legacy_code="payload_fields_forbidden")
    samples = manifest.get("samples")
    if not isinstance(samples, list) or len(samples) != EXPECTED_SAMPLE_COUNT:
        actual = len(samples) if isinstance(samples, list) else 0
        code = f"sample_count:{actual}; expected:{EXPECTED_SAMPLE_COUNT}"
        blockers.append(code)
        blocked_reasons.append(
            {
                "scope": "manifest",
                "field": "samples",
                "reason": "count_mismatch",
                "code": code,
                "actual": actual,
                "expected": EXPECTED_SAMPLE_COUNT,
            }
        )
        samples = samples if isinstance(samples, list) else []

    if manifest.get("dataset") != EXPECTED_DATASET:
        add_manifest_reason("dataset_source", "missing_or_unexpected")
    if manifest.get("dataset_revision") != EXPECTED_DATASET_REVISION:
        add_manifest_reason("dataset_revision", "missing_or_unexpected")
    if manifest.get("split") != EXPECTED_SPLIT:
        add_manifest_reason("dataset_split", "missing_or_unexpected")
    if not _SHA256.fullmatch(str(manifest.get("dataset_sha256", ""))):
        add_manifest_reason("dataset_sha256", "missing_or_invalid")
    for digest_field in ("dataset_source_sha256", "source_manifest_sha256"):
        digest = manifest.get(digest_field)
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            add_manifest_reason(digest_field, "missing_or_invalid")
    if not _GIT_SHA.fullmatch(str(manifest.get("swebench_code_revision", ""))):
        add_manifest_reason("swebench_code_revision", "missing_or_invalid")

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, sample in enumerate(samples):
        row_reasons: list[dict[str, Any]] = []

        def add_sample_reason(
            field: str,
            reason: str,
            task_id: str | None,
            *,
            legacy_code: str | None = None,
        ) -> None:
            code = f"{field}:{reason}"
            locator = task_id or f"sample[{index}]"
            blockers.append(f"{locator}:{legacy_code or code}")
            detail: dict[str, Any] = {
                "scope": "sample",
                "sample_index": index,
                "field": field,
                "reason": reason,
                "code": code,
            }
            if task_id is not None:
                detail["task_id"] = task_id
            blocked_reasons.append(detail)
            row_reasons.append(detail)

        if not isinstance(sample, dict):
            add_sample_reason("sample", "not_an_object", None, legacy_code="not_an_object")
            rows.append(
                {
                    "sample_index": index,
                    "task_id": None,
                    "status": "blocked",
                    "blocked_reasons": row_reasons,
                }
            )
            continue
        raw_task_id = sample.get("task_id")
        has_task_id = isinstance(raw_task_id, str) and bool(raw_task_id.strip())
        task_id = raw_task_id.strip() if has_task_id else None
        if not has_task_id:
            add_sample_reason("task_id", "missing_or_invalid", None)
        elif task_id in seen:
            add_sample_reason(
                "task_id", "duplicate", task_id, legacy_code="duplicate_task_id"
            )
        if task_id is not None:
            seen.add(task_id)
        if set(sample) - _SAMPLE_FIELDS:
            add_sample_reason("fields", "unknown_fields", task_id)
        if not _GIT_SHA.fullmatch(str(sample.get("base_commit", ""))):
            add_sample_reason("base_commit", "missing_or_invalid", task_id)
        if not _SHA256.fullmatch(str(sample.get("snapshot_sha256", ""))):
            add_sample_reason("snapshot_sha256", "missing_or_invalid", task_id)
        if not _SHA256.fullmatch(str(sample.get("visible_tests_sha256", ""))):
            add_sample_reason("visible_tests_sha256", "missing_or_invalid", task_id)
        if not _SHA256.fullmatch(str(sample.get("hidden_test_patch_sha256", ""))):
            add_sample_reason("hidden_test_patch_sha256", "missing_or_invalid", task_id)
        image_digest = sample.get("docker_image_digest", "")
        image_digest_valid = isinstance(image_digest, str) and bool(
            _IMAGE_DIGEST.fullmatch(image_digest)
        )
        if not image_digest_valid:
            add_sample_reason("docker_image_digest", "missing_or_unpinned", task_id)
        if sample.get("local_image_cached") is not True:
            add_sample_reason(
                "local_image_cached", "missing", task_id, legacy_code="local_image_cache:missing"
            )
        elif image_digest_valid and sample.get("observed_local_image_digest") != image_digest:
            add_sample_reason(
                "observed_local_image_digest",
                "mismatch",
                task_id,
                legacy_code="local_image_digest:mismatch",
            )
        runtime = sample.get("runtime")
        if isinstance(runtime, dict) and set(runtime) - _RUNTIME_FIELDS:
            add_sample_reason("runtime", "unknown_fields", task_id)
        if not isinstance(runtime, dict) or not runtime.get("python"):
            add_sample_reason("runtime.python", "missing", task_id)
        if (
            not isinstance(runtime, dict)
            or not isinstance(runtime.get("timeout_seconds"), int)
            or isinstance(runtime["timeout_seconds"], bool)
            or runtime["timeout_seconds"] <= 0
        ):
            add_sample_reason("runtime.timeout_seconds", "missing_or_invalid", task_id)
        if sample.get("hidden_test_scope") != "independent_verification_only":
            add_sample_reason("hidden_test_scope", "not_isolated", task_id)
        if sample.get("agent_workspace_has_hidden_tests") is not False:
            add_sample_reason(
                "agent_workspace_has_hidden_tests",
                "not_isolated",
                task_id,
                legacy_code="hidden_tests_may_enter_agent_workspace",
            )
        leaked = _FORBIDDEN_CONTENT_KEYS.intersection(sample)
        if leaked:
            add_sample_reason(
                "payload", "fields_forbidden", task_id, legacy_code="payload_fields_forbidden"
            )
        rows.append(
            {
                "sample_index": index,
                "task_id": task_id,
                "status": "blocked" if row_reasons else "ready",
                "blocked_reasons": row_reasons,
            }
        )

    return {
        "status": "blocked" if blockers else "ready",
        "sample_count": len(samples),
        "ready_count": sum(row["status"] == "ready" for row in rows),
        "blocked_count": sum(row["status"] == "blocked" for row in rows),
        "samples": rows,
        "blockers": blockers,
        "blocked_reasons": blocked_reasons,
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
