import copy
import json
from pathlib import Path

from evals.public_cases.cp2_task_freeze import (
    _manifest_sha256,
    _task_source_sha256,
    build_candidate_manifest,
    validate_task_freeze,
)


ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = ROOT / "evals/public_cases/cp2/five-sample-materialization.json"


def _synthetic_ready_pair():
    source = {
        "dataset": "synthetic-public-set",
        "dataset_revision": "rev-1",
        "dataset_source_sha256": "a" * 64,
        "dataset_sha256": "b" * 64,
        "source_manifest_sha256": "c" * 64,
        "swebench_code_revision": "d" * 40,
        "split": "test",
        "samples": [],
    }
    for index in range(15):
        source["samples"].append({
            "task_id": f"repo__project-{index}",
            "repository": "org/project",
            "license": "MIT",
            "base_commit": f"{index:040x}",
            "pull_request_url": f"https://github.com/org/project/pull/{index + 1}",
            "problem_statement_sha256": f"{index + 1:064x}",
            "docker_image_tag": "swebench/synthetic:locked",
            "visible_tests_sha256": f"{index + 101:064x}",
            "hidden_test_patch_sha256": "must-not-enter-projection",
            "gold_patch": "must-not-enter-projection",
        })
    manifest = build_candidate_manifest(source)
    for task in manifest["tasks"]:
        task.update({
            "license_source_url": "https://example.org/license",
            "license_source_sha256": "e" * 64,
            "base_commit_verified": True,
            "problem_statement_source_url": "https://example.org/issue",
            "problem_statement_materialized": True,
        })
        task["task_source_sha256"] = _task_source_sha256(task)
    manifest["manifest_sha256"] = _manifest_sha256(manifest)
    return source, manifest


def test_synthetic_fifteen_task_freeze_can_pass_and_excludes_hidden_fields():
    source, manifest = _synthetic_ready_pair()
    result = validate_task_freeze(manifest, source)
    assert result["status"] == "ready"
    assert result["task_count"] == 15
    assert result["model_calls"] == result["downloads"] == 0
    assert all("hidden_test_patch_sha256" not in task for task in manifest["tasks"])
    assert all("gold_patch" not in task for task in manifest["tasks"])


def test_current_five_task_candidate_is_blocked_with_missing_evidence():
    source = json.loads(SOURCE_PATH.read_text(encoding="utf-8"))
    candidate = build_candidate_manifest(source)
    result = validate_task_freeze(candidate, source)
    assert result["status"] == "blocked"
    assert result["task_count"] == 5
    assert "tasks:below_minimum_15" in result["blockers"]
    assert "dataset:sha256_missing_or_invalid" in result["blockers"]
    assert any(item.endswith(":license_provenance_missing") for item in result["blockers"])
    assert any(item.endswith(":base_commit_unverified") for item in result["blockers"])
    assert any(item.endswith(":problem_statement_source_unverified") for item in result["blockers"])
    assert any(item.endswith(":visible_tests_sha256_missing_or_invalid") for item in result["blockers"])


def test_duplicate_task_id_problem_hash_or_pull_request_is_blocked():
    for duplicate_field in ("task_id", "problem_statement_sha256", "pull_request_url"):
        source, manifest = _synthetic_ready_pair()
        manifest["tasks"][1][duplicate_field] = manifest["tasks"][0][duplicate_field]
        manifest["tasks"][1]["task_source_sha256"] = _task_source_sha256(manifest["tasks"][1])
        manifest["manifest_sha256"] = _manifest_sha256(manifest)
        result = validate_task_freeze(manifest, source)
        assert result["status"] == "blocked", duplicate_field
        assert any("duplicate_" in blocker for blocker in result["blockers"]), duplicate_field


def test_source_or_manifest_tampering_is_blocked():
    source, manifest = _synthetic_ready_pair()
    changed_source = copy.deepcopy(source)
    changed_source["samples"][0]["repository"] = "attacker/changed"
    assert "source:projection_sha256_mismatch" in validate_task_freeze(manifest, changed_source)["blockers"]

    changed_manifest = copy.deepcopy(manifest)
    changed_manifest["tasks"][0]["license"] = "changed"
    assert "manifest:sha256_mismatch" in validate_task_freeze(changed_manifest, source)["blockers"]


def test_unexpected_payload_field_is_rejected_without_echoing_value():
    source, manifest = _synthetic_ready_pair()
    manifest["tasks"][0]["prompt_text"] = "PRIVATE_SENTINEL"
    result = validate_task_freeze(manifest, source)
    assert result["status"] == "blocked"
    assert "task[0]:fields_invalid" in result["blockers"]
    assert "PRIVATE_SENTINEL" not in json.dumps(result)

