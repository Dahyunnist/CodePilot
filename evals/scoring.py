"""Evidence-safe scoring for frozen repair benchmark rows."""

from __future__ import annotations

from collections import Counter
from typing import Any, Iterable


EVIDENCE_KINDS = {"real_model", "scripted_oracle", "mock"}
PASS = "passed"


def strict_model_pass(row: dict[str, Any]) -> bool:
    """Count only complete real-model runs with an identified patch and all test gates."""
    if row.get("evidence_kind") != "real_model" or row.get("status") != "success":
        return False
    patch_sha = row.get("patch_sha256")
    if not isinstance(patch_sha, str) or len(patch_sha) != 64:
        return False
    if any(character not in "0123456789abcdef" for character in patch_sha):
        return False
    return all(row.get(field) == PASS for field in ("agent_tests", "visible_tests", "hidden_tests"))


def summarize(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Keep model scores separate from oracle and mock evidence."""
    materialized = list(rows)
    kinds = Counter(row.get("evidence_kind", "unknown") for row in materialized)
    real_rows = [row for row in materialized if row.get("evidence_kind") == "real_model"]
    passes = sum(strict_model_pass(row) for row in real_rows)
    failures: Counter[str] = Counter()
    for row in real_rows:
        if strict_model_pass(row):
            continue
        failure = row.get("failure_type") or row.get("status") or "unclassified"
        if failure == "success":
            failure = "incomplete_or_invalid_evidence"
        failures[str(failure)] += 1
    return {
        "sample_count": len(materialized),
        "evidence_counts": dict(sorted(kinds.items())),
        "real_model_count": len(real_rows),
        "real_model_strict_passes": passes,
        "real_model_strict_rate": passes / len(real_rows) if real_rows else None,
        "real_model_failures": dict(sorted(failures.items())),
        "scripted_oracle_count": kinds.get("scripted_oracle", 0),
        "mock_count": kinds.get("mock", 0),
    }


PAIR_FIELDS = (
    "task_id",
    "task_manifest_sha256",
    "repo_tree_sha256",
    "visible_tests_sha256",
    "runtime_sha256",
    "model",
    "agent_source_sha256",
)


def pair_mismatches(control: dict[str, Any], candidate: dict[str, Any]) -> list[str]:
    """Return frozen-task/runtime differences that invalidate an A/B comparison."""
    return [field for field in PAIR_FIELDS if control.get(field) != candidate.get(field)]
