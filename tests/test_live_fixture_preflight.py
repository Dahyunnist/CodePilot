import hashlib
import json

from evals.live_fixture_preflight import _digest, preflight


def _manifest():
    fixtures = []
    for i in range(12):
        fixtures.append({
            "fixture_id": f"synthetic-{i}",
            "source": "synthetic",
            "source_sha256": hashlib.sha256(f"input-{i}".encode()).hexdigest(),
            "input_path": f"input-{i}.txt",
            "expected_tests_path": f"test-{i}.txt",
        })
    value = {"schema_version": 1, "fixtures": fixtures}
    value["manifest_sha256"] = _digest(value)
    return value


class _FakePath:
    """Small in-memory Path substitute, avoiding filesystem and network access."""
    def __init__(self, files=None, value=""):
        self.files = files or {}
        self.value = value

    def __truediv__(self, child):
        return _FakePath(self.files, child)

    def is_file(self):
        return self.value in self.files

    def read_bytes(self):
        return self.files[self.value]


def test_complete_synthetic_fixture_set_still_blocked_without_budget_approval():
    manifest = _manifest()
    files = {}
    for fixture in manifest["fixtures"]:
        content = fixture["fixture_id"].replace("synthetic-", "input-").encode()
        files[fixture["input_path"]] = content
        files[fixture["expected_tests_path"]] = b"assert true"
    # Align input hashes with the synthetic files, then reseal manifest.
    for fixture in manifest["fixtures"]:
        fixture["source_sha256"] = hashlib.sha256(files[fixture["input_path"]]).hexdigest()
    manifest["manifest_sha256"] = _digest({k: v for k, v in manifest.items() if k != "manifest_sha256"})
    result = preflight(manifest, _FakePath(files), {"schema_version": 1})
    assert result["status"] == "blocked"
    assert result["fixture_count"] == result["unique_fixture_count"] == 12
    assert "ledger:contract_missing_or_invalid" in result["blockers"]
    assert result["model_calls"] == 0 and result["ledger_values_read"] is False


def test_missing_manifest_fixtures_and_ledger_fail_closed():
    result = preflight({}, _FakePath(), None)
    assert result["status"] == "blocked"
    assert "manifest:missing_or_unknown_fields" in result["blockers"]
    assert "fixtures:expected_exactly_12" in result["blockers"]
    assert "ledger:contract_missing_or_invalid" in result["blockers"]
    assert result["model_calls"] == 0


def test_fixture_path_escape_and_duplicate_are_rejected():
    manifest = _manifest()
    manifest["fixtures"][1]["fixture_id"] = manifest["fixtures"][0]["fixture_id"]
    manifest["fixtures"][0]["input_path"] = "../outside"
    manifest["manifest_sha256"] = _digest({k: v for k, v in manifest.items() if k != "manifest_sha256"})
    result = preflight(manifest, _FakePath(), {})
    assert result["status"] == "blocked"
    assert "fixture[0]:input_path_unsafe_or_missing" in result["blockers"]
    assert "fixture[1]:id_missing_or_duplicate" in result["blockers"]

