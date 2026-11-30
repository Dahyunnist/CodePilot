from evals.public_cases.cp2_materialization import validate_materialization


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
                "runtime": {"python": "python", "timeout_seconds": 120},
                "hidden_test_scope": "independent_verification_only",
                "agent_workspace_has_hidden_tests": False,
            }
        )
    return {
        "dataset": "SWE-bench/SWE-bench_Lite",
        "dataset_sha256": "f" * 64,
        "split": "test",
        "samples": samples,
    }


def test_five_complete_synthetic_materializations_pass():
    result = validate_materialization(_manifest())

    assert result["status"] == "ready"
    assert result["ready_count"] == 5
    assert result["blocked_count"] == 0
    assert result["model_calls"] == result["downloads"] == 0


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


def test_wrong_split_or_sample_count_blocks_entire_materialization():
    manifest = _manifest()
    manifest["split"] = "train"
    manifest["samples"].pop()

    result = validate_materialization(manifest)

    assert result["status"] == "blocked"
    assert "dataset_split:missing_or_unexpected" in result["blockers"]
    assert "sample_count:4; expected:5" in result["blockers"]
