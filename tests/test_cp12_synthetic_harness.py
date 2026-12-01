import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).parents[1]
DATASET = ROOT / "evals" / "synthetic_cp12"


def test_frozen_public_manifest_has_twelve_hashed_synthetic_inputs():
    manifest = json.loads((DATASET / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["synthetic_only"] is True
    assert manifest["blind"] is False
    assert manifest["fixture_count"] == 12
    assert len(manifest["fixtures"]) == 12
    assert len({row["fixture_id"] for row in manifest["fixtures"]}) == 12
    for row in manifest["fixtures"]:
        for path_key, hash_key in (
            ("issue_path", "issue_sha256"),
            ("source_path", "source_sha256"),
            ("tests_path", "tests_sha256"),
        ):
            path = DATASET / row[path_key]
            assert path.is_file()
            assert hashlib.sha256(path.read_bytes()).hexdigest() == row[hash_key]


def test_each_fixture_has_distinct_nonempty_manual_oracle():
    manifest = json.loads((DATASET / "manifest.json").read_text(encoding="utf-8"))
    for row in manifest["fixtures"]:
        source = DATASET / row["source_path"]
        gold = DATASET / "private_gold" / row["fixture_id"] / "solution.py"
        assert gold.is_file()
        assert gold.read_text(encoding="utf-8").strip()
        assert gold.read_bytes() != source.read_bytes()


def test_dataset_claims_only_oracle_calibration_not_agent_score():
    source = json.loads((DATASET / "cases.json").read_text(encoding="utf-8"))
    manifest = json.loads((DATASET / "manifest.json").read_text(encoding="utf-8"))
    assert source["synthetic_only"] is True
    assert manifest["oracle_source"] == "local_manual_gold_not_in_manifest"
    assert (ROOT / ".gitignore").read_text(encoding="utf-8").find(
        "evals/synthetic_cp12/private_gold/"
    ) >= 0


def test_runner_report_binds_result_to_frozen_manifest_and_is_repeatable(tmp_path):
    from scripts.run_cp12_scripted import run

    manifest_path = DATASET / "manifest.json"
    first = run(tmp_path / "first.json")
    second = run(tmp_path / "second.json")
    expected_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    for report in (first, second):
        assert report["manifest_sha256"] == expected_sha
        assert report["status"] == "passed"
        assert report["baseline_red"] == report["manual_oracle_green"] == 12
        assert report["model_calls"] == 0
        assert report["agent_success_rate"] is None
    assert first["cases"] == second["cases"]


def test_scripted_agent_report_is_labeled_and_bound_to_the_frozen_suite():
    report_path = ROOT / "docs" / "learning" / "cp12-scripted-agent-report-2026-12-01.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    manifest = json.loads((DATASET / "manifest.json").read_text(encoding="utf-8"))
    expected_sha = hashlib.sha256((DATASET / "manifest.json").read_bytes()).hexdigest()

    assert report["evidence_kind"] == "scripted_oracle"
    assert report["synthetic_only"] is True
    assert report["blind"] is False
    assert report["manifest_sha256"] == expected_sha
    assert report["fixture_count"] == report["baseline_failures"] == 12
    assert report["scripted_oracle_agent_passes"] == 12
    assert report["model_calls"] == report["network_calls"] == 0
    assert report["real_model_metrics"] is None
    assert [case["fixture_id"] for case in report["cases"]] == [
        row["fixture_id"] for row in manifest["fixtures"]
    ]
    assert all(case["baseline_exit_code"] == 1 for case in report["cases"])
    assert all(case["agent_status"] == "success" for case in report["cases"])
    assert all(case["post_patch_tests_passed"] and case["verified"] for case in report["cases"])
    assert all(case["scripted_provider_calls"] == 7 for case in report["cases"])
