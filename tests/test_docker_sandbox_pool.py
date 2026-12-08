from __future__ import annotations

import sys
import tarfile
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from codepilot.docker_sandbox_pool import (
    _write_archive,
    build_create_command,
    build_exec_command,
)
from codepilot.tools.execute import run_tests
from codepilot.tools.registry import ToolRegistry


def test_warm_container_has_networkless_ephemeral_workspace_and_no_host_mounts():
    command = build_create_command("codepilot-runner:0.1", "codepilot-warm-0123456789ab")

    assert "--network" in command and command[command.index("--network") + 1] == "none"
    assert "--read-only" in command
    assert command[command.index("--user") + 1] == "10001:10001"
    assert command[command.index("--memory") + 1] == "512m"
    assert command[command.index("--cpus") + 1] == "1"
    assert "--mount" not in command
    assert any(value.startswith("/workspace:rw,noexec,nosuid") for value in command)


def test_warm_exec_translates_pytest_to_container_python_and_limits_pytest_cache():
    command = build_exec_command(
        "codepilot-warm-0123456789ab",
        [sys.executable, "-m", "pytest", "tests/test_execute.py", "-q"],
        "python",
    )

    assert command[command.index("codepilot-warm-0123456789ab") + 1:] == [
        "python", "-m", "pytest", "tests/test_execute.py", "-q", "-p",
        "no:cacheprovider", "--basetemp=/tmp/pytest-tmp",
    ]
    assert "--basetemp=/tmp/pytest-tmp" in command
    assert "--network" not in command
    assert "PYTHONPATH=/workspace/src:/workspace" in command


def test_warm_sandbox_identity_is_validated():
    with pytest.raises(ValueError, match="invalid warm sandbox name"):
        build_create_command("image", "user-controlled-name")
    with pytest.raises(ValueError, match="invalid warm sandbox identity"):
        build_exec_command("bad-name", [sys.executable, "-m", "pytest"], "python")


def test_project_archive_excludes_local_secrets_caches_and_symlinks(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "app.py").write_text("print('ok')\n", encoding="utf-8")
    (root / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
    (root / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    (root / "private.pem").write_text("private\n", encoding="utf-8")
    (root / ".tmp").mkdir()
    (root / ".tmp" / "debug.txt").write_text("local\n", encoding="utf-8")
    (root / ".aws").mkdir()
    (root / ".aws" / "credentials").write_text("secret\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    try:
        (root / "escape.txt").symlink_to(outside)
    except OSError:
        pass

    from io import BytesIO
    stream = BytesIO()
    _write_archive(root, stream)
    stream.seek(0)
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        names = set(archive.getnames())

    assert "app.py" in names
    assert ".env.example" in names
    assert ".env" not in names
    assert not any(name.startswith(".aws/") for name in names)
    assert "private.pem" not in names
    assert ".tmp/debug.txt" not in names
    assert "escape.txt" not in names


def test_warm_pool_is_opt_in_for_docker_tool_registry(tmp_path, monkeypatch):
    sentinel = object()
    monkeypatch.setenv("CODEPILOT_WARM_SANDBOX_POOL", "1")
    monkeypatch.setattr(
        "codepilot.docker_sandbox_pool.get_warm_pool", lambda image: sentinel,
    )

    registry = ToolRegistry(
        tmp_path, ["python", "-m", "pytest", "tests"],
        execution_mode="docker", docker_image="local-runner:1",
    )

    assert registry.context.docker_sandbox_pool is sentinel


def test_registry_falls_back_when_warm_pool_cannot_start(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEPILOT_WARM_SANDBOX_POOL", "1")

    def fail_start(_image):
        raise RuntimeError("synthetic Docker unavailable")

    monkeypatch.setattr("codepilot.docker_sandbox_pool.get_warm_pool", fail_start)
    registry = ToolRegistry(
        tmp_path, ["python", "-m", "pytest", "tests"], execution_mode="docker",
    )

    assert registry.context.docker_sandbox_pool is None


def test_run_tests_delegates_to_opt_in_warm_pool(tmp_path):
    observed = {}

    class FakePool:
        def run(self, repo_root, command, *, docker_python, timeout_seconds):
            observed.update({
                "repo_root": repo_root,
                "command": command,
                "docker_python": docker_python,
                "timeout_seconds": timeout_seconds,
            })
            return CompletedProcess(["docker", "exec"], 0, "4 passed\n", "")

    result = run_tests(
        tmp_path, ["python", "-m", "pytest", "tests", "-q"],
        execution_mode="docker", docker_sandbox_pool=FakePool(),
    )

    assert result.ok is True
    assert result.exit_code == 0
    assert observed["repo_root"] == tmp_path.resolve()
    assert observed["command"][1:3] == ["-m", "pytest"]


def test_run_tests_falls_back_to_disposable_container_on_pool_error(tmp_path, monkeypatch):
    class BrokenPool:
        def run(self, *_args, **_kwargs):
            raise RuntimeError("synthetic pool failure")

    observed = {}

    def fake_run(command, **kwargs):
        observed["command"] = command
        observed["kwargs"] = kwargs
        return CompletedProcess(command, 0, "4 passed\n", "")

    monkeypatch.setattr("codepilot.tools.execute.subprocess.run", fake_run)
    result = run_tests(
        tmp_path, ["python", "-m", "pytest", "tests", "-q"],
        execution_mode="docker", docker_sandbox_pool=BrokenPool(),
    )

    assert result.ok is True
    assert observed["command"][0:2] == ["docker", "run"]
    assert "--network" in observed["command"]
