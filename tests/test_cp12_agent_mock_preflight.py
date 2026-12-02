import json


def test_missing_manifest_writes_redacted_blocked_report(tmp_path, monkeypatch):
    from scripts import run_cp12_agent_mock as runner

    output = tmp_path / "blocked.json"
    monkeypatch.setattr(runner, "MANIFEST", tmp_path / "missing-manifest.json")

    report = runner.run(output)

    assert report["status"] == "blocked"
    assert report["blocker_code"] == "manifest_missing"
    assert report["fixture_count"] == 0
    assert report["cases"] == []
    assert report["model_calls"] == report["network_calls"] == 0
    assert report["real_model_metrics"] is None
    serialized = json.dumps(report)
    assert str(tmp_path) not in serialized
    assert "gold" not in serialized.casefold()


def test_missing_local_manual_oracle_blocks_before_any_fixture_run(tmp_path, monkeypatch):
    from scripts import run_cp12_agent_mock as runner

    output = tmp_path / "blocked-oracle.json"
    monkeypatch.setattr(runner, "GOLD_ROOT", tmp_path / "missing-private-gold")

    report = runner.run(output)

    assert report["status"] == "blocked"
    assert report["blocker_code"] == "manual_oracle_missing"
    assert report["fixture_count"] == 0
    assert report["cases"] == []
    assert report["model_calls"] == report["network_calls"] == 0
    assert report["real_model_metrics"] is None
    serialized = json.dumps(report)
    assert str(tmp_path) not in serialized
    assert "solution.py" not in serialized


def test_cli_returns_blocked_exit_code_and_report(tmp_path, monkeypatch, capsys):
    import sys
    from scripts import run_cp12_agent_mock as runner

    output = tmp_path / "cli-blocked.json"
    monkeypatch.setattr(runner, "_manifest", lambda: (_ for _ in ()).throw(
        runner.PreflightFailure("fixture_input_missing")))
    monkeypatch.setattr(sys, "argv", ["run_cp12_agent_mock.py", "--output", str(output)])

    exit_code = runner.main()

    assert exit_code == 2
    assert json.loads(output.read_text(encoding="utf-8"))["blocker_code"] == "fixture_input_missing"
    assert '"status": "blocked"' in capsys.readouterr().out
