"""Minimal reproducibility manifest for one benchmark run."""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_MANIFEST_FIELDS = frozenset({
    "schema_version", "project", "run_id", "trace_id", "git_sha", "dataset", "model",
    "prompt_sha256", "tool_schema_sha256", "runtime_digest", "budget",
    "scorer_sha256", "gold_source", "cost_usd", "manifest_sha256",
})


def build_run_manifest(
    *,
    project: str,
    run_id: str,
    trace_id: str,
    git_sha: str,
    dataset: str,
    dataset_sha256: str,
    split: str,
    model: str,
    prompt_sha256: str,
    tool_schema_sha256: str,
    runtime_digest: str,
    max_steps: int,
    max_tokens: int,
    scorer_sha256: str,
    gold_source: str,
    gold_sha256: str,
    cost_usd: float | None = None,
) -> dict[str, Any]:
    """Build a content-free manifest; gold provenance stays separate from inputs."""
    if not project or "/" in project or "\\" in project:
        raise ValueError("project must be a short name, not a path")
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError("run_id must be a safe non-empty identifier")
    if not isinstance(trace_id, str) or not _RUN_ID.fullmatch(trace_id):
        raise ValueError("trace_id must be a safe non-empty identifier")
    if not re.fullmatch(r"[0-9a-f]{40}", git_sha):
        raise ValueError("git_sha must be a full lowercase Git SHA")
    if not dataset or not split or not model or not gold_source:
        raise ValueError("dataset, split, model, and gold_source are required")
    if not runtime_digest.startswith("sha256:") or not _SHA256.fullmatch(runtime_digest[7:]):
        raise ValueError("runtime_digest must be sha256:<64 lowercase hex>")
    if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in (max_steps, max_tokens)):
        raise ValueError("max_steps and max_tokens must be positive integers")
    if cost_usd is not None and (
        not isinstance(cost_usd, (int, float))
        or isinstance(cost_usd, bool)
        or not math.isfinite(cost_usd)
        or cost_usd < 0
    ):
        raise ValueError("cost_usd must be null or a non-negative number")
    hashes = {
        "dataset_sha256": dataset_sha256,
        "prompt_sha256": prompt_sha256,
        "tool_schema_sha256": tool_schema_sha256,
        "scorer_sha256": scorer_sha256,
        "gold_sha256": gold_sha256,
    }
    if any(not isinstance(value, str) or not _SHA256.fullmatch(value) for value in hashes.values()):
        raise ValueError("all manifest content hashes must be 64 lowercase hex")
    if gold_source == dataset:
        raise ValueError("gold source must be recorded separately from benchmark input")

    manifest = {
        "schema_version": 1,
        "project": project,
        "run_id": run_id,
        "trace_id": trace_id,
        "git_sha": git_sha,
        "dataset": {"name": dataset, "sha256": dataset_sha256, "split": split},
        "model": model,
        "prompt_sha256": prompt_sha256,
        "tool_schema_sha256": tool_schema_sha256,
        "runtime_digest": runtime_digest,
        "budget": {"max_steps": max_steps, "max_tokens": max_tokens},
        "scorer_sha256": scorer_sha256,
        "gold_source": {"name": gold_source, "sha256": gold_sha256},
        "cost_usd": cost_usd,
    }
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
    manifest["manifest_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return manifest


def validate_run_manifest(manifest: dict[str, Any]) -> bool:
    """Validate the manifest digest and its required provenance fields."""
    if not isinstance(manifest, dict) or set(manifest) != _MANIFEST_FIELDS:
        return False
    digest = manifest.get("manifest_sha256")
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        return False
    payload = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    try:
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return False
    if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != digest:
        return False
    try:
        dataset = payload["dataset"]
        budget = payload["budget"]
        gold_source = payload["gold_source"]
        cost = payload["cost_usd"]
        if not isinstance(dataset, dict) or set(dataset) != {"name", "sha256", "split"}:
            return False
        if not isinstance(budget, dict) or set(budget) != {"max_steps", "max_tokens"}:
            return False
        if not isinstance(gold_source, dict) or set(gold_source) != {"name", "sha256"}:
            return False
        if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
            return False
        if (
            not isinstance(payload["project"], str)
            or not payload["project"]
            or "/" in payload["project"]
            or "\\" in payload["project"]
        ):
            return False
        if not isinstance(payload["model"], str) or not payload["model"]:
            return False
        if not isinstance(dataset["name"], str) or not dataset["name"]:
            return False
        if not isinstance(dataset["split"], str) or not dataset["split"]:
            return False
        if not isinstance(gold_source["name"], str) or not gold_source["name"]:
            return False
        if any(
            type(budget[field]) is not int or budget[field] <= 0
            for field in ("max_steps", "max_tokens")
        ):
            return False
        if cost is not None and (
            not isinstance(cost, (int, float))
            or isinstance(cost, bool)
            or not math.isfinite(cost)
            or cost < 0
        ):
            return False
        return bool(
            _RUN_ID.fullmatch(payload["run_id"])
            and _RUN_ID.fullmatch(payload["trace_id"])
            and re.fullmatch(r"[0-9a-f]{40}", payload["git_sha"])
            and _SHA256.fullmatch(dataset["sha256"])
            and _SHA256.fullmatch(payload["prompt_sha256"])
            and _SHA256.fullmatch(payload["tool_schema_sha256"])
            and _SHA256.fullmatch(payload["scorer_sha256"])
            and isinstance(payload["runtime_digest"], str)
            and payload["runtime_digest"].startswith("sha256:")
            and _SHA256.fullmatch(payload["runtime_digest"][7:])
            and gold_source["name"] != dataset["name"]
            and _SHA256.fullmatch(gold_source["sha256"])
        )
    except (KeyError, TypeError):
        return False
