import json

from codepilot.report import write_json_run_report
from codepilot.schemas import RunResult, ToolResult


def test_json_run_report_is_bounded_and_redacts_diagnosis_secrets(tmp_path):
    result = RunResult(
        status="success",
        run_id="synthetic-run",
        final_text="Fixed parser. api_key=sk-abcdefghijklmnopqrstuvwxyz",
        steps=4,
        tokens=120,
        elapsed_ms=250,
        test_result=ToolResult(
            tool_name="run_tests", ok=True, exit_code=0, duration_ms=90,
        ),
    )

    path = write_json_run_report(result, tmp_path / "result.json")
    report = json.loads(path.read_text(encoding="utf-8"))

    assert report == {
        "schema_version": 1,
        "status": "success",
        "failure_type": None,
        "steps": 4,
        "tokens": 120,
        "elapsed_ms": 250,
        "test": {
            "passed": True,
            "exit_code": 0,
            "elapsed_ms": 90,
            "error_type": None,
        },
        "agent_diagnosis": "Fixed parser. =[REDACTED]",
    }


def test_json_run_report_marks_tests_missing_without_claiming_success(tmp_path):
    result = RunResult(status="failed", run_id="synthetic-run")

    path = write_json_run_report(result, tmp_path / "result.json")

    assert json.loads(path.read_text(encoding="utf-8"))["test"] is None
