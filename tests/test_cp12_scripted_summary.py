import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "reports" / "cp12-scripted-summary-2026-12-02.json"


def test_cp12_scripted_summary_is_aggregate_and_source_bound():
    report = json.loads(REPORT.read_text(encoding="utf-8"))

    assert report["status"] == "completed"
    assert report["source_identity"]["git_sha"] == "40d4b6eb7dc9243d0f4d4662ef4230f9f24fe8f0"
    assert report["synthetic_only"] is True
    assert report["blind"] is False
    assert report["fixture_count"] == 12
    assert report["baseline_failures"] == 12
    assert report["scripted_oracle_agent_passes"] == 12
    assert report["scripted_provider_calls"] == 84
    assert report["model_calls"] == 0
    assert report["network_calls"] == 0
    assert report["real_model_metrics"] is None
    assert "cases" not in report
