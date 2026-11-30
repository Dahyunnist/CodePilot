from evals.scoring import pair_mismatches, strict_model_pass, summarize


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
