"""Minimal reproducibility manifest for one benchmark run."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def build_run_manifest(
    *,
    project: str,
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
    if not re.fullmatch(r"[0-9a-f]{40}", git_sha):
        raise ValueError("git_sha must be a full lowercase Git SHA")
    if not dataset or not split or not model or not gold_source:
        raise ValueError("dataset, split, model, and gold_source are required")
    if not runtime_digest.startswith("sha256:") or not _SHA256.fullmatch(runtime_digest[7:]):
        raise ValueError("runtime_digest must be sha256:<64 lowercase hex>")
    if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in (max_steps, max_tokens)):
        raise ValueError("max_steps and max_tokens must be positive integers")
    if cost_usd is not None and (not isinstance(cost_usd, (int, float)) or cost_usd < 0):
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
    digest = manifest.get("manifest_sha256")
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        return False
    payload = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != digest:
        return False
    try:
        return bool(
            payload["project"]
            and re.fullmatch(r"[0-9a-f]{40}", payload["git_sha"])
            and payload["dataset"]["name"]
            and _SHA256.fullmatch(payload["dataset"]["sha256"])
            and payload["dataset"]["split"]
            and payload["model"]
            and _SHA256.fullmatch(payload["prompt_sha256"])
            and _SHA256.fullmatch(payload["tool_schema_sha256"])
            and _SHA256.fullmatch(payload["scorer_sha256"])
            and payload["runtime_digest"].startswith("sha256:")
            and _SHA256.fullmatch(payload["runtime_digest"][7:])
            and payload["gold_source"]["name"] != payload["dataset"]["name"]
            and _SHA256.fullmatch(payload["gold_source"]["sha256"])
            and payload["budget"]["max_steps"] > 0
            and payload["budget"]["max_tokens"] > 0
            and (payload["cost_usd"] is None or payload["cost_usd"] >= 0)
        )
    except (KeyError, TypeError):
        return False
