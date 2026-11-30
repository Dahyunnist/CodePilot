"""Fail-closed preflight for resuming one frozen CP-2 task."""

from __future__ import annotations

from typing import Any

from evals.manifest import validate_run_manifest
from evals.public_cases.cp2_materialization import validate_materialization


_REQUEST_FIELDS = frozenset({"task_id", "run_manifest_sha256"})


def validate_single_task_resume(
    request: dict[str, Any],
    *,
    run_manifest: dict[str, Any],
    materialization: dict[str, Any],
) -> dict[str, Any]:
    """Validate resume locks only; this function never starts a benchmark run."""
    blockers: list[str] = []

    if not isinstance(request, dict) or set(request) != _REQUEST_FIELDS:
        blockers.append("resume_request_invalid")

    task_id = request.get("task_id") if isinstance(request, dict) else None
    if not isinstance(task_id, str) or not task_id.strip():
        blockers.append("task_id_missing")
        task_id = None
    else:
        task_id = task_id.strip()

    run_manifest_valid = validate_run_manifest(run_manifest)
    if not run_manifest_valid:
        blockers.append("run_manifest_invalid_or_unfrozen")
    expected_manifest_sha = (
        request.get("run_manifest_sha256") if isinstance(request, dict) else None
    )
    if (
        not isinstance(expected_manifest_sha, str)
        or not run_manifest_valid
        or expected_manifest_sha != run_manifest.get("manifest_sha256")
    ):
        blockers.append("run_manifest_sha256_mismatch")

    if isinstance(materialization, dict):
        materialized = validate_materialization(materialization)
    else:
        materialized = {"status": "blocked", "samples": []}
        blockers.append("materialization_invalid")
    if materialized["status"] != "ready":
        blockers.append("materialization_not_frozen")

    run_dataset = run_manifest.get("dataset") if isinstance(run_manifest, dict) else None
    if not isinstance(run_dataset, dict) or not isinstance(materialization, dict):
        blockers.append("dataset_lock_mismatch")
    elif any(
        (
            run_dataset.get("name") != materialization.get("dataset"),
            run_dataset.get("sha256") != materialization.get("dataset_sha256"),
            run_dataset.get("split") != materialization.get("split"),
        )
    ):
        blockers.append("dataset_lock_mismatch")

    if task_id is not None:
        matching_rows = [
            row for row in materialized["samples"] if row["task_id"] == task_id
        ]
        if len(matching_rows) != 1 or matching_rows[0]["status"] != "ready":
            blockers.append("task_not_uniquely_frozen")

    return {
        "status": "ready_to_resume" if not blockers else "blocked",
        "task_id": task_id,
        "blocked_reasons": list(dict.fromkeys(blockers)),
        "benchmark_started": False,
        "model_calls": 0,
        "container_runs": 0,
    }
