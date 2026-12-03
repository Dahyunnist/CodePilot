import copy
import hashlib
import json

import pytest

from evals.manifest import build_run_manifest
from evals.public_cases.cp2_resume import validate_single_task_resume


def _run_manifest():
    return build_run_manifest(
        project="CodePilot",
        run_id="synthetic-run",
        trace_id="synthetic-trace",
        git_sha="1" * 40,
        dataset="SWE-bench/SWE-bench_Lite",
        dataset_sha256="2" * 64,
        split="test",
        model="synthetic-model",
        prompt_sha256="3" * 64,
        tool_schema_sha256="4" * 64,
        runtime_digest="sha256:" + "5" * 64,
        max_steps=10,
        max_tokens=1000,
        scorer_sha256="6" * 64,
        gold_source="synthetic-independent-source",
        gold_sha256="7" * 64,
    )


def _materialization():
    samples = []
    for index in range(5):
        image = f"swebench/sample-{index}@sha256:" + "8" * 64
        samples.append(
            {
                "task_id": f"synthetic-{index}",
                "base_commit": "9" * 40,
                "snapshot_sha256": "a" * 64,
                "visible_tests_sha256": "b" * 64,
                "hidden_test_patch_sha256": "c" * 64,
                "docker_image_digest": image,
                "local_image_cached": True,
                "observed_local_image_digest": image,
                "runtime": {"python": "python", "timeout_seconds": 120},
                "hidden_test_scope": "independent_verification_only",
                "agent_workspace_has_hidden_tests": False,
            }
        )
    return {
        "dataset": "SWE-bench/SWE-bench_Lite",
        "dataset_revision": "SWE-bench/SWE-bench_Lite:test",
        "dataset_sha256": "2" * 64,
        "dataset_source_sha256": "d" * 64,
        "source_manifest_sha256": "e" * 64,
        "swebench_code_revision": "f" * 40,
        "split": "test",
        "materialization_status": "ready",
        "samples": samples,
        "model_calls": 0,
        "downloads": 0,
    }


def _request(run_manifest, task_id="synthetic-2"):
    return {
        "task_id": task_id,
        "run_manifest_sha256": run_manifest["manifest_sha256"],
    }


def test_single_task_resume_accepts_fully_locked_synthetic_inputs():
    run_manifest = _run_manifest()

    result = validate_single_task_resume(
        _request(run_manifest),
        run_manifest=run_manifest,
        materialization=_materialization(),
    )

    assert result == {
        "status": "ready_to_resume",
        "task_id": "synthetic-2",
        "blocked_reasons": [],
        "benchmark_started": False,
        "model_calls": 0,
        "container_runs": 0,
    }


@pytest.mark.parametrize(
    ("section", "field"),
    [
        ("dataset", "sha256"),
        ("root", "git_sha"),
        ("root", "runtime_digest"),
        ("root", "scorer_sha256"),
    ],
)
def test_single_task_resume_fails_closed_without_required_version_locks(section, field):
    run_manifest = _run_manifest()
    broken = copy.deepcopy(run_manifest)
    target = broken[section] if section != "root" else broken
    target[field] = None
    payload = {key: value for key, value in broken.items() if key != "manifest_sha256"}
    broken["manifest_sha256"] = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()

    result = validate_single_task_resume(
        _request(run_manifest),
        run_manifest=broken,
        materialization=_materialization(),
    )

    assert result["status"] == "blocked"
    assert "run_manifest_invalid_or_unfrozen" in result["blocked_reasons"]
    assert result["benchmark_started"] is False
    assert result["model_calls"] == result["container_runs"] == 0


def test_single_task_resume_requires_matching_frozen_manifest_digest():
    run_manifest = _run_manifest()
    request = _request(run_manifest)
    request["run_manifest_sha256"] = "0" * 64

    result = validate_single_task_resume(
        request, run_manifest=run_manifest, materialization=_materialization()
    )

    assert result["status"] == "blocked"
    assert result["blocked_reasons"] == ["run_manifest_sha256_mismatch"]


def test_single_task_resume_rejects_unfrozen_or_ambiguous_task_id():
    run_manifest = _run_manifest()
    materialization = _materialization()
    materialization["samples"][0]["task_id"] = "synthetic-2"

    result = validate_single_task_resume(
        _request(run_manifest),
        run_manifest=run_manifest,
        materialization=materialization,
    )

    assert result["status"] == "blocked"
    assert "materialization_not_frozen" in result["blocked_reasons"]
    assert "task_not_uniquely_frozen" in result["blocked_reasons"]


def test_single_task_resume_rejects_dataset_sha_mismatch_and_unknown_request_fields():
    run_manifest = _run_manifest()
    materialization = _materialization()
    materialization["dataset_sha256"] = "0" * 64
    request = _request(run_manifest)
    request["checkpoint_path"] = "must-not-be-echoed"

    result = validate_single_task_resume(
        request, run_manifest=run_manifest, materialization=materialization
    )

    assert result["status"] == "blocked"
    assert "resume_request_invalid" in result["blocked_reasons"]
    assert "dataset_lock_mismatch" in result["blocked_reasons"]
    assert "must-not-be-echoed" not in str(result)


def test_single_task_resume_blocks_invalid_materialization_input():
    run_manifest = _run_manifest()

    result = validate_single_task_resume(
        _request(run_manifest),
        run_manifest=run_manifest,
        materialization=None,
    )

    assert result["status"] == "blocked"
    assert "materialization_invalid" in result["blocked_reasons"]
    assert result["benchmark_started"] is False
