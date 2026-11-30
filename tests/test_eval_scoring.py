import hashlib
import json

import pytest

from evals.scoring import pair_mismatches, strict_model_pass, summarize
from evals.manifest import build_run_manifest, validate_run_manifest
from codepilot.tracing import TraceLogger


def _complete_row(**updates):
    row = {
        "evidence_kind": "real_model",
        "status": "success",
        "patch_sha256": "a" * 64,
        "agent_tests": "passed",
        "visible_tests": "passed",
        "hidden_tests": "passed",
    }
    row.update(updates)
    return row


def test_only_complete_real_model_evidence_counts_as_strict_pass():
    assert strict_model_pass(_complete_row())
    assert not strict_model_pass(_complete_row(evidence_kind="scripted_oracle"))
    assert not strict_model_pass(_complete_row(evidence_kind="mock"))
    assert not strict_model_pass(_complete_row(hidden_tests="not_run"))
    assert not strict_model_pass(_complete_row(patch_sha256=""))
    assert not strict_model_pass(_complete_row(patch_sha256="z" * 64))


def test_summary_keeps_oracle_mock_and_model_failures_separate():
    report = summarize(
        [
            _complete_row(),
            _complete_row(status="budget_exceeded", failure_type="budget"),
            _complete_row(hidden_tests="not_run"),
            _complete_row(evidence_kind="scripted_oracle"),
            _complete_row(evidence_kind="mock"),
        ]
    )

    assert report["sample_count"] == 5
    assert report["real_model_count"] == 3
    assert report["real_model_strict_passes"] == 1
    assert report["real_model_strict_rate"] == 1 / 3
    assert report["real_model_failures"] == {
        "budget": 1,
        "incomplete_or_invalid_evidence": 1,
    }
    assert report["scripted_oracle_count"] == 1
    assert report["mock_count"] == 1


def test_refusal_and_incomplete_runs_are_failures_not_dropped_samples():
    report = summarize(
        [
            _complete_row(status="needs_user_input", failure_type="clarification"),
            _complete_row(status="needs_approval", failure_type="approval"),
        ]
    )

    assert report["real_model_count"] == 2
    assert report["real_model_strict_passes"] == 0
    assert report["real_model_strict_rate"] == 0
    assert report["real_model_failures"] == {"approval": 1, "clarification": 1}


def test_summary_does_not_export_prompts_gold_or_private_fields():
    report = summarize(
        [
            _complete_row(
                prompt="PRIVATE_PROMPT_SENTINEL",
                gold_patch="PRIVATE_GOLD_SENTINEL",
                api_key="PRIVATE_KEY_SENTINEL",
            )
        ]
    )

    serialized = str(report)
    assert "PRIVATE_PROMPT_SENTINEL" not in serialized
    assert "PRIVATE_GOLD_SENTINEL" not in serialized
    assert "PRIVATE_KEY_SENTINEL" not in serialized


def test_run_manifest_is_hash_locked_and_contains_no_prompt_or_gold_payload(tmp_path):
    manifest = build_run_manifest(
        project="CodePilot",
        run_id="synthetic-run",
        trace_id="synthetic-trace",
        git_sha="a" * 40,
        dataset="public-fixture-v1",
        dataset_sha256="b" * 64,
        split="test",
        model="synthetic-model",
        prompt_sha256="c" * 64,
        tool_schema_sha256="d" * 64,
        runtime_digest="sha256:" + "e" * 64,
        max_steps=8,
        max_tokens=20_000,
        scorer_sha256="f" * 64,
        gold_source="isolated-test-oracle",
        gold_sha256="1" * 64,
        cost_usd=None,
    )

    assert validate_run_manifest(manifest)
    assert manifest["cost_usd"] is None
    assert manifest["run_id"] == "synthetic-run"
    assert manifest["trace_id"] == "synthetic-trace"
    assert manifest["gold_source"]["name"] == "isolated-test-oracle"
    assert "prompt" not in manifest
    assert "gold_patch" not in manifest
    trace_path = tmp_path / "trace.jsonl"
    TraceLogger(trace_path, manifest["run_id"], manifest["trace_id"]).event(
        "run_started", 0
    )
    trace_event = json.loads(trace_path.read_text(encoding="utf-8").splitlines()[0])
    assert trace_event["run_id"] == manifest["run_id"]
    assert trace_event["trace_id"] == manifest["trace_id"]
    manifest["budget"]["max_steps"] = 9
    assert not validate_run_manifest(manifest)


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("run_id", None),
        ("trace_id", None),
        ("run_id", "unsafe/id"),
        ("trace_id", ""),
    ],
)
def test_run_manifest_rejects_invalid_trace_identity_even_with_valid_digest(
    field, invalid_value
):
    manifest = build_run_manifest(
        project="CodePilot",
        run_id="synthetic-run",
        trace_id="synthetic-trace",
        git_sha="a" * 40,
        dataset="public-fixture-v1",
        dataset_sha256="b" * 64,
        split="test",
        model="scripted-fixture",
        prompt_sha256="c" * 64,
        tool_schema_sha256="d" * 64,
        runtime_digest="sha256:" + "e" * 64,
        max_steps=8,
        max_tokens=20_000,
        scorer_sha256="f" * 64,
        gold_source="isolated-test-oracle",
        gold_sha256="1" * 64,
        cost_usd=None,
    )
    manifest[field] = invalid_value
    payload = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    manifest["manifest_sha256"] = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    assert not validate_run_manifest(manifest)


@pytest.mark.parametrize("field", ["run_id", "trace_id"])
def test_run_manifest_rejects_missing_trace_identity_field(field):
    manifest = build_run_manifest(
        project="CodePilot",
        run_id="synthetic-run",
        trace_id="synthetic-trace",
        git_sha="a" * 40,
        dataset="public-fixture-v1",
        dataset_sha256="b" * 64,
        split="test",
        model="scripted-fixture",
        prompt_sha256="c" * 64,
        tool_schema_sha256="d" * 64,
        runtime_digest="sha256:" + "e" * 64,
        max_steps=8,
        max_tokens=20_000,
        scorer_sha256="f" * 64,
        gold_source="isolated-test-oracle",
        gold_sha256="1" * 64,
        cost_usd=None,
    )
    del manifest[field]

    assert not validate_run_manifest(manifest)


@pytest.mark.parametrize(
    ("container", "field"),
    [
        (None, "prompt"),
        (None, "api_key"),
        ("dataset", "hidden_tests"),
        ("gold_source", "gold_patch"),
    ],
)
def test_run_manifest_rejects_sensitive_or_unknown_fields_even_with_valid_digest(
    container, field
):
    manifest = build_run_manifest(
        project="CodePilot",
        run_id="synthetic-run",
        trace_id="synthetic-trace",
        git_sha="a" * 40,
        dataset="public-fixture-v1",
        dataset_sha256="b" * 64,
        split="test",
        model="scripted-fixture",
        prompt_sha256="c" * 64,
        tool_schema_sha256="d" * 64,
        runtime_digest="sha256:" + "e" * 64,
        max_steps=8,
        max_tokens=20_000,
        scorer_sha256="f" * 64,
        gold_source="isolated-test-oracle",
        gold_sha256="1" * 64,
        cost_usd=None,
    )
    target = manifest if container is None else manifest[container]
    target[field] = "PRIVATE_SENTINEL"
    payload = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    manifest["manifest_sha256"] = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    assert not validate_run_manifest(manifest)


@pytest.mark.parametrize("cost", [True, -0.01, float("inf"), float("nan")])
def test_run_manifest_rejects_invalid_cost_values(cost):
    with pytest.raises(ValueError, match="cost_usd"):
        build_run_manifest(
            project="CodePilot",
            run_id="synthetic-run",
            trace_id="synthetic-trace",
            git_sha="a" * 40,
            dataset="public-fixture-v1",
            dataset_sha256="b" * 64,
            split="test",
            model="scripted-fixture",
            prompt_sha256="c" * 64,
            tool_schema_sha256="d" * 64,
            runtime_digest="sha256:" + "e" * 64,
            max_steps=8,
            max_tokens=20_000,
            scorer_sha256="f" * 64,
            gold_source="isolated-test-oracle",
            gold_sha256="1" * 64,
            cost_usd=cost,
        )


def test_run_manifest_rejects_gold_source_aliasing_dataset():
    with pytest.raises(ValueError, match="separately"):
        build_run_manifest(
            project="CodePilot",
            run_id="synthetic-run",
            trace_id="synthetic-trace",
            git_sha="a" * 40,
            dataset="public-fixture-v1",
            dataset_sha256="b" * 64,
            split="test",
            model="mock-model",
            prompt_sha256="c" * 64,
            tool_schema_sha256="d" * 64,
            runtime_digest="sha256:" + "e" * 64,
            max_steps=8,
            max_tokens=20_000,
            scorer_sha256="f" * 64,
            gold_source="public-fixture-v1",
            gold_sha256="1" * 64,
        )


def test_pair_requires_same_frozen_task_runtime_model_and_source():
    control = {
        "task_id": "case-1",
        "task_manifest_sha256": "a" * 64,
        "repo_tree_sha256": "b" * 64,
        "visible_tests_sha256": "c" * 64,
        "runtime_sha256": "d" * 64,
        "model": "model-a",
        "agent_source_sha256": "e" * 64,
        "variant": "control",
    }
    candidate = {**control, "variant": "skill"}

    assert pair_mismatches(control, candidate) == []
    candidate["runtime_sha256"] = "f" * 64
    assert pair_mismatches(control, candidate) == ["runtime_sha256"]
