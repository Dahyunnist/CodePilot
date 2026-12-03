import hashlib
import json
from pathlib import Path

import pytest

from evals.public_cases.cp2_materialization import validate_materialization
from evals.manifest import validate_run_manifest


def _manifest():
    samples = []
    for index in range(5):
        samples.append(
            {
                "task_id": f"synthetic-{index}",
                "base_commit": "a" * 40,
                "snapshot_sha256": "b" * 64,
                "visible_tests_sha256": "c" * 64,
                "hidden_test_patch_sha256": "d" * 64,
                "docker_image_digest": f"swebench/sample-{index}@sha256:" + "e" * 64,
                "local_image_cached": True,
                "observed_local_image_digest": f"swebench/sample-{index}@sha256:" + "e" * 64,
                "runtime": {"python": "python", "timeout_seconds": 120},
                "hidden_test_scope": "independent_verification_only",
                "agent_workspace_has_hidden_tests": False,
            }
        )
    return {
        "dataset": "SWE-bench/SWE-bench_Lite",
        "dataset_revision": "SWE-bench/SWE-bench_Lite:test",
        "dataset_sha256": "f" * 64,
        "dataset_source_sha256": "e" * 64,
        "source_manifest_sha256": "d" * 64,
        "swebench_code_revision": "a" * 40,
        "split": "test",
        "samples": samples,
    }


def test_five_complete_synthetic_materializations_pass():
    result = validate_materialization(_manifest())

    assert result["status"] == "ready"
    assert result["ready_count"] == 5
    assert result["blocked_count"] == 0
    assert result["model_calls"] == result["downloads"] == 0


def test_missing_local_image_stably_blocks_sample():
    manifest = _manifest()
    manifest["samples"][3]["local_image_cached"] = False
    manifest["samples"][3]["observed_local_image_digest"] = None

    result = validate_materialization(manifest)

    assert result["status"] == "blocked"
    assert result["ready_count"] == 4
    assert result["blocked_count"] == 1
    assert "synthetic-3:local_image_cache:missing" in result["blockers"]


def test_real_public_five_sample_manifest_is_blocked_without_artifacts():
    path = Path("evals/public_cases/cp2/five-sample-materialization.json")
    manifest = json.loads(path.read_text(encoding="utf-8"))

    result = validate_materialization(manifest)

    assert result["sample_count"] == 5
    assert result["status"] == "blocked"
    assert result["ready_count"] == 0
    assert result["blocked_count"] == 5
    assert result["downloads"] == result["model_calls"] == 0
    assert sum("local_image_cache:missing" in blocker for blocker in result["blockers"]) == 5


def test_not_executed_run_manifest_is_hash_locked_and_cannot_claim_results():
    root = Path(__file__).parents[1]
    path = root / "evals/public_cases/cp2/not-executed-run-manifest.json"
    run_manifest = json.loads(path.read_text(encoding="utf-8"))
    payload = {key: value for key, value in run_manifest.items() if key != "manifest_sha256"}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    source = json.loads(
        (root / "evals/public_cases/cp2/five-sample-materialization.json").read_text(
            encoding="utf-8"
        )
    )

    assert hashlib.sha256(canonical.encode("utf-8")).hexdigest() == run_manifest["manifest_sha256"]
    assert set(run_manifest) == {
        "schema_version", "kind", "status", "execution_status", "evidence_kind",
        "project", "git_sha", "run_id", "trace_id", "dataset", "model", "prompt_sha256",
        "tool_schema_sha256", "runtime_digest", "budget", "scorer_sha256",
        "gold_source", "cost_usd", "model_calls", "container_runs", "result",
        "blocked_reasons", "manifest_sha256",
    }
    assert set(run_manifest["dataset"]) == {
        "name", "revision", "split", "source_manifest_sha256", "sha256", "task_count"
    }
    assert set(run_manifest["budget"]) == {
        "max_steps", "max_test_attempts", "max_tokens"
    }
    assert set(run_manifest["gold_source"]) == {"name", "sha256"}
    assert run_manifest["status"] == "not_executed"
    assert run_manifest["execution_status"] == "blocked"
    assert run_manifest["model_calls"] == run_manifest["container_runs"] == 0
    assert run_manifest["result"] is None
    assert run_manifest["dataset"]["task_count"] == len(source["samples"]) == 5
    assert run_manifest["dataset"]["source_manifest_sha256"] == source["source_manifest_sha256"]
    assert run_manifest["dataset"]["sha256"] is None
    assert run_manifest["run_id"] is None
    assert run_manifest["trace_id"] is None
    assert not validate_run_manifest(run_manifest)
    assert run_manifest["model"] is None
    assert run_manifest["prompt_sha256"] is None
    assert run_manifest["tool_schema_sha256"] is None
    assert run_manifest["runtime_digest"] is None
    assert all(value is None for value in run_manifest["budget"].values())
    assert run_manifest["scorer_sha256"] is None
    assert run_manifest["gold_source"] == {"name": None, "sha256": None}
    assert run_manifest["cost_usd"] is None
    assert run_manifest["blocked_reasons"]


def test_dataset_revision_and_observed_image_digest_must_match():
    manifest = _manifest()
    manifest["dataset_revision"] = "SWE-bench/SWE-bench_Lite:train"
    manifest["samples"][1]["observed_local_image_digest"] = "f" * 64

    result = validate_materialization(manifest)

    assert result["status"] == "blocked"
    assert "dataset_revision:missing_or_unexpected" in result["blockers"]
    assert "synthetic-1:local_image_digest:mismatch" in result["blockers"]


def test_missing_artifact_blocks_sample_and_never_skips_it():
    manifest = _manifest()
    del manifest["samples"][2]["docker_image_digest"]

    result = validate_materialization(manifest)

    assert result["status"] == "blocked"
    assert result["sample_count"] == 5
    assert result["ready_count"] == 4
    assert result["blocked_count"] == 1
    assert "synthetic-2:docker_image_digest:missing_or_unpinned" in result["blockers"]


def test_hidden_test_workspace_leak_and_raw_patch_content_block_manifest():
    manifest = _manifest()
    manifest["samples"][0]["agent_workspace_has_hidden_tests"] = True
    manifest["samples"][0]["hidden_test_patch_content"] = "synthetic private payload"

    result = validate_materialization(manifest)

    assert result["status"] == "blocked"
    assert "synthetic-0:hidden_tests_may_enter_agent_workspace" in result["blockers"]
    assert "synthetic-0:payload_fields_forbidden" in result["blockers"]
    assert "synthetic private payload" not in str(result)


@pytest.mark.parametrize(
    ("scope", "field"),
    [
        ("manifest", "prompt_text"),
        ("manifest", "hidden_tests"),
        ("sample", "gold"),
        ("sample", "hidden_test_sources"),
        ("runtime", "command_output"),
    ],
)
def test_unknown_payload_fields_block_materialization_without_echo(scope, field):
    manifest = _manifest()
    target = {
        "manifest": manifest,
        "sample": manifest["samples"][0],
        "runtime": manifest["samples"][0]["runtime"],
    }[scope]
    target[field] = "SYNTHETIC_PRIVATE_PAYLOAD_SENTINEL"

    result = validate_materialization(manifest)

    assert result["status"] == "blocked"
    assert "SYNTHETIC_PRIVATE_PAYLOAD_SENTINEL" not in str(result)
    assert any(reason["reason"] == "unknown_fields" for reason in result["blocked_reasons"])


@pytest.mark.parametrize("field", ["model_calls", "downloads"])
def test_nonzero_execution_counters_block_materialization(field):
    manifest = _manifest()
    manifest[field] = 1

    result = validate_materialization(manifest)

    assert result["status"] == "blocked"
    assert ("manifest", None, field, "must_be_zero") in {
        (reason["scope"], reason.get("sample_index"), reason["field"], reason["reason"])
        for reason in result["blocked_reasons"]
    }


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("dataset_source_sha256", None),
        ("dataset_source_sha256", "short"),
        ("source_manifest_sha256", None),
        ("source_manifest_sha256", "short"),
        ("swebench_code_revision", None),
        ("swebench_code_revision", "short"),
    ],
)
def test_source_and_upstream_revision_digests_are_required(field, invalid_value):
    manifest = _manifest()
    manifest[field] = invalid_value

    result = validate_materialization(manifest)

    assert result["status"] == "blocked"
    assert ("manifest", None, field, "missing_or_invalid") in {
        (reason["scope"], reason.get("sample_index"), reason["field"], reason["reason"])
        for reason in result["blocked_reasons"]
    }


def test_wrong_split_or_sample_count_blocks_entire_materialization():
    manifest = _manifest()
    manifest["split"] = "train"
    manifest["samples"].pop()

    result = validate_materialization(manifest)

    assert result["status"] == "blocked"
    assert "dataset_split:missing_or_unexpected" in result["blockers"]
    assert "sample_count:4; expected:5" in result["blockers"]


def test_missing_or_blank_task_ids_block_materialization():
    manifest = _manifest()
    del manifest["samples"][0]["task_id"]
    manifest["samples"][1]["task_id"] = "  "

    result = validate_materialization(manifest)

    assert result["status"] == "blocked"
    assert "sample[0]:task_id:missing_or_invalid" in result["blockers"]
    assert "sample[1]:task_id:missing_or_invalid" in result["blockers"]
    assert result["samples"][0]["task_id"] is None
    assert result["samples"][1]["task_id"] is None


def test_duplicate_task_ids_block_materialization_after_whitespace_normalization():
    manifest = _manifest()
    manifest["samples"][1]["task_id"] = f" {manifest['samples'][0]['task_id']} "

    result = validate_materialization(manifest)

    assert result["status"] == "blocked"
    assert "synthetic-0:duplicate_task_id" in result["blockers"]


def test_structured_blocked_reasons_name_each_missing_reproduction_artifact():
    manifest = _manifest()
    del manifest["dataset_revision"]
    sample = manifest["samples"][2]
    del sample["visible_tests_sha256"]
    del sample["hidden_test_patch_sha256"]
    del sample["docker_image_digest"]
    sample["runtime"] = {}

    result = validate_materialization(manifest)

    assert result["status"] == "blocked"
    assert result["sample_count"] == len(result["samples"]) == 5
    assert result["ready_count"] == 4
    assert result["blocked_count"] == 1
    reasons = {
        (reason["scope"], reason.get("sample_index"), reason["field"], reason["reason"])
        for reason in result["blocked_reasons"]
    }
    assert ("manifest", None, "dataset_revision", "missing_or_unexpected") in reasons
    assert ("sample", 2, "visible_tests_sha256", "missing_or_invalid") in reasons
    assert ("sample", 2, "hidden_test_patch_sha256", "missing_or_invalid") in reasons
    assert ("sample", 2, "docker_image_digest", "missing_or_unpinned") in reasons
    assert ("sample", 2, "runtime.python", "missing") in reasons
    assert ("sample", 2, "runtime.timeout_seconds", "missing_or_invalid") in reasons
    assert result["samples"][2]["task_id"] == "synthetic-2"
    assert len(result["samples"][2]["blocked_reasons"]) == 5


def test_invalid_sample_row_is_preserved_without_placeholder_task_id():
    manifest = _manifest()
    manifest["samples"][1] = None

    result = validate_materialization(manifest)

    assert result["sample_count"] == len(result["samples"]) == 5
    assert result["blocked_count"] == 1
    assert result["samples"][1]["sample_index"] == 1
    assert result["samples"][1]["task_id"] is None
    assert result["samples"][1]["blocked_reasons"][0]["code"] == "sample:not_an_object"
