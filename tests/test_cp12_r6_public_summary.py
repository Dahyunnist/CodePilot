import json
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_r6_public_summary_and_docs_preserve_metric_boundaries():
    report = json.loads((ROOT / "reports/cp12-live-model-2026-12-03.json").read_text(encoding="utf-8"))
    assert report["fixture_count"] == 12
    assert report["baseline_red_count"] == 12
    assert report["post_repair_test_pass_count"] == 12
    assert report["model_calls"] == 72
    assert report["input_tokens"] == 207736
    assert report["output_tokens"] == 6271
    assert report["estimated_cost_cny"] == 0.523845
    assert sum(case["steps"] for case in report["cases"]) / 12 == 6.75
    assert sum(case["suggest_tests_elapsed_ms"] for case in report["cases"]) == 393
    statuses = [case["agent_status"] for case in report["cases"]]
    assert statuses.count("success") == 2
    assert statuses.count("failed") == 9
    assert statuses.count("budget_exceeded") == 1
    reasons = Counter(case.get("failure_reason_code") for case in report["cases"] if case["agent_status"] == "failed")
    assert reasons == {"model_request_error_unclassified": 9}
    budget_reasons = [case.get("budget_reason_code") for case in report["cases"] if case["agent_status"] == "budget_exceeded"]
    assert budget_reasons == ["request_and_finalization_reserve"]
    assert "real_model_metrics" not in report

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "(DEVELOPMENT.md)" in readme
    readme = (ROOT / "DEVELOPMENT.md").read_text(encoding="utf-8")
    analysis = (ROOT / "docs/learning/cp12-real-model-failure-analysis-2026-12-02.md").read_text(encoding="utf-8")
    for document in (readme, analysis):
        assert "不可计算" in document
        assert "207,736/6,271" in document
        assert "2/12" in document
    assert "不是修复迭代" in readme
    assert "没有对照基线" in readme
