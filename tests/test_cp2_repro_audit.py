import hashlib
import json

import pytest

from evals.public_cases import cp2_repro_audit as audit


def _task(**updates):
    task = {
        "task_id": "pytest-dev__pytest-5221",
        "repo": "pytest-dev/pytest",
        "license": "MIT",
        "base_commit": "a" * 40,
        "issue_url": "https://github.com/pytest-dev/pytest/issues/5221",
        "pull_request_url": "https://github.com/pytest-dev/pytest/pull/5221",
        "problem_statement_sha256": "b" * 64,
        "docker_image": "swebench/sweb.eval.x86_64.pytest-dev_1776_pytest-5221:latest",
        "gold_patch_sha256": "must-not-copy",
        "hidden_test_patch_sha256": "must-not-copy",
        "hidden_test_files": ["testing/hidden_test.py"],
    }
    task.update(updates)
    return task


def test_public_projection_keeps_identity_and_drops_patch_metadata():
    projected = audit.public_task_projection(_task())

    assert projected["base_commit"] == "a" * 40
    assert projected["license"] == "MIT"
    assert projected["docker_image_tag"].endswith(":latest")
    assert not any("hidden" in key or "gold" in key for key in projected)
    assert "testing/hidden_test.py" not in repr(projected)


@pytest.mark.parametrize(
    "updates",
    [
        {"license": "NOASSERTION"},
        {"base_commit": "short"},
        {"docker_image": "example.invalid/user/image:latest"},
    ],
)
def test_public_projection_rejects_unreviewed_metadata(updates):
    with pytest.raises(ValueError):
        audit.public_task_projection(_task(**updates))


def test_snapshot_records_safe_runtime_evidence_and_gaps(tmp_path, monkeypatch):
    source_root = tmp_path / "source"
    for relative in audit.SOURCE_FILES:
        path = source_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# fixed source\n", encoding="utf-8")
    prepare = source_root / "evals/public_cases/prepare_swebench_lite.py"
    prepare.write_text(
        "VISIBLE_TESTS = {'pytest-dev__pytest-5221': ('testing/public.py', 'def test_public(): pass\\n')}\n",
        encoding="utf-8",
    )
    frozen = tmp_path / "frozen.json"
    frozen.write_text(
        json.dumps(
            {
                "benchmark": "SWE-bench Lite",
                "dataset_revision": "dataset:test",
                "dataset_source_sha256": "c" * 64,
                "swebench_code_revision": "d" * 40,
                "task_count": 1,
                "tasks": [_task()],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        audit, "docker_image_digest", lambda _image: "registry/image@sha256:" + "e" * 64
    )
    monkeypatch.setattr(audit, "docker_source_archive", lambda *_args: "f" * 64)

    snapshot = audit.build_snapshot(frozen, source_root, "1" * 40, inspect_docker=True)

    assert snapshot["model_calls"] == 0
    assert snapshot["hidden_or_gold_payloads_read"] is False
    assert snapshot["per_run_parameters"] is None
    assert snapshot["tasks"][0]["base_commit_object_available"] is True
    assert snapshot["tasks"][0]["source_archive_sha256"] == "f" * 64
    assert snapshot["visible_test_sources"]["pytest-dev__pytest-5221"]["source_sha256"] == hashlib.sha256(
        b"def test_public(): pass\n"
    ).hexdigest()
    assert not any("hidden" in key or "gold" in key for key in snapshot["tasks"][0])


def test_docker_archive_probe_is_networkless_and_read_only(monkeypatch):
    seen = {}

    class Completed:
        returncode = 0
        stdout = "a" * 64 + "  -\n"
        stderr = ""

    def fake_run(args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return Completed()

    monkeypatch.setattr(audit.subprocess, "run", fake_run)
    digest = audit.docker_source_archive("registry/image@sha256:" + "e" * 64, "a" * 40)

    assert digest == "a" * 64
    assert "--network" in seen["args"] and "none" in seen["args"]
    assert "--read-only" in seen["args"]
    assert "-v" not in seen["args"]
    assert "hidden" not in " ".join(seen["args"])
    assert "gold" not in " ".join(seen["args"])
    assert seen["kwargs"]["timeout"] == 180
