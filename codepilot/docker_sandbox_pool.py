"""One-shot pool of prestarted, networkless Docker test sandboxes."""

from __future__ import annotations

import atexit
import os
import re
import subprocess
import sys
import tarfile
import threading
import uuid
from pathlib import Path
from typing import BinaryIO


_EXCLUDED_DIRS = {
    ".git", ".aws", ".codex", ".credentials", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".secrets", ".ssh", ".tmp", ".venv", "__pycache__",
    "build", "dist", "node_modules", "venv",
}
_SECRET_SUFFIXES = {".key", ".pem", ".p12", ".pfx"}
_SECRET_NAMES = {"id_rsa", "id_ed25519", "credentials", "credentials.json"}
_MAX_SNAPSHOT_FILES = 50_000
_MAX_SNAPSHOT_BYTES = 384 * 1024 * 1024


def build_create_command(image: str, name: str) -> list[str]:
    """Build one bounded warm container command; no host paths are mounted."""
    if not re.fullmatch(r"codepilot-warm-[a-f0-9]{12}", name):
        raise ValueError("invalid warm sandbox name")
    return [
        "docker", "create", "--pull", "never", "--name", name, "--network", "none", "--read-only",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "128", "--memory", "512m", "--cpus", "1",
        "--user", "10001:10001", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
        "--tmpfs", "/workspace:rw,noexec,nosuid,size=512m,mode=1777",
        "--workdir", "/workspace", image, "python", "-c",
        "import time; time.sleep(2147483647)",
    ]


def build_exec_command(container: str, command: list[str], docker_python: str) -> list[str]:
    """Translate an approved host pytest/Django command to the warm container."""
    if not re.fullmatch(r"codepilot-warm-[a-f0-9]{12}", container):
        raise ValueError("invalid warm sandbox identity")
    executable = Path(command[0]).name.casefold()
    is_python = Path(command[0]).resolve() == Path(sys.executable).resolve()
    if is_python:
        args = [docker_python, *command[1:]]
    elif executable in {"pytest", "pytest.exe", "py.test", "py.test.exe"}:
        args = [docker_python, "-m", "pytest", *command[1:]]
    else:
        raise ValueError("unsupported warm sandbox test command")
    if args[1:3] == ["-m", "pytest"]:
        args.extend(["-p", "no:cacheprovider", "--basetemp=/tmp/pytest-tmp"])
    return [
        "docker", "exec", "--user", "10001:10001", "--workdir", "/workspace",
        "--env", "PYTHONDONTWRITEBYTECODE=1", "--env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        "--env", "PYTHONPATH=/workspace/src:/workspace", container, *args,
    ]


def _excluded_file(path: Path) -> bool:
    name = path.name.casefold()
    if name == ".git" or name.startswith(".env") and name != ".env.example":
        return True
    return path.suffix.casefold() in _SECRET_SUFFIXES or name in _SECRET_NAMES


def _write_archive(root: Path, stream: BinaryIO) -> None:
    """Stream a bounded project snapshot, excluding local secrets and caches."""
    root = root.resolve(strict=True)
    file_count = 0
    total_bytes = 0
    with tarfile.open(fileobj=stream, mode="w|") as archive:
        for current, dirnames, filenames in os.walk(root, followlinks=False):
            current_path = Path(current)
            dirnames[:] = [
                name for name in dirnames
                if name.casefold() not in _EXCLUDED_DIRS and not (current_path / name).is_symlink()
            ]
            for name in dirnames:
                path = current_path / name
                archive.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)
            for name in filenames:
                path = current_path / name
                if path.is_symlink() or _excluded_file(path):
                    continue
                file_count += 1
                total_bytes += path.stat().st_size
                if file_count > _MAX_SNAPSHOT_FILES or total_bytes > _MAX_SNAPSHOT_BYTES:
                    raise ValueError("workspace snapshot exceeds safe size limits")
                archive.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)


class DockerSandboxPool:
    """Lease a prestarted container once, then destroy and replenish it."""

    def __init__(self, image: str):
        if not image or any(char.isspace() for char in image):
            raise ValueError("invalid Docker image")
        self.image = image
        self._idle: list[str] = []
        self._lock = threading.Condition()
        self._closed = False
        self._refill_thread: threading.Thread | None = None
        self._refill_error: Exception | None = None
        self._idle.append(self._create_one())

    @staticmethod
    def _docker(args: list[str], *, timeout: float = 30, check: bool = True,
                **kwargs) -> subprocess.CompletedProcess:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                                check=False, shell=False, **kwargs)
        if check and result.returncode:
            detail = (result.stderr or result.stdout or "").strip()[:300]
            raise RuntimeError("warm Docker sandbox operation failed" +
                               (f": {detail}" if detail else ""))
        return result

    def _create_one(self) -> str:
        name = f"codepilot-warm-{uuid.uuid4().hex[:12]}"
        self._docker(build_create_command(self.image, name))
        try:
            self._docker(["docker", "start", name])
        except Exception:
            self._docker(["docker", "rm", "-f", name], check=False)
            raise
        return name

    def _lease(self, timeout: float) -> str:
        with self._lock:
            if not self._lock.wait_for(
                    lambda: self._idle or self._closed or self._refill_error is not None,
                    timeout=timeout):
                raise TimeoutError("warm Docker sandbox pool wait timed out")
            if self._closed:
                raise RuntimeError("warm Docker sandbox pool is closed")
            if self._refill_error is not None:
                raise RuntimeError("warm Docker sandbox pool refill failed") from self._refill_error
            return self._idle.pop()

    def _refill(self) -> None:
        replacement = None
        try:
            replacement = self._create_one()
            with self._lock:
                if not self._closed:
                    self._idle.append(replacement)
                    self._lock.notify()
                    replacement = None
        except Exception as exc:
            with self._lock:
                self._refill_error = exc
                self._lock.notify_all()
        finally:
            if replacement is not None:
                self._docker(["docker", "rm", "-f", replacement], check=False)
            with self._lock:
                if self._refill_thread is threading.current_thread():
                    self._refill_thread = None
                self._lock.notify_all()

    def _schedule_refill(self) -> None:
        with self._lock:
            if self._closed or self._idle or self._refill_thread is not None:
                return
            thread = threading.Thread(target=self._refill, name="codepilot-sandbox-refill", daemon=True)
            self._refill_thread = thread
            thread.start()

    def run(self, repo_root: Path, command: list[str], *, docker_python: str,
            timeout_seconds: float) -> subprocess.CompletedProcess:
        container = self._lease(timeout_seconds)
        try:
            copier = subprocess.Popen(
                ["docker", "exec", "-i", "--user", "10001:10001", container,
                 "tar", "-xf", "-", "-C", "/workspace"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                shell=False,
            )
            assert copier.stdin is not None
            try:
                _write_archive(repo_root, copier.stdin)
            except BaseException:
                copier.stdin.close()
                try:
                    copier.communicate(timeout=60)
                except subprocess.TimeoutExpired:
                    copier.kill()
                    copier.communicate()
                raise
            finally:
                if not copier.stdin.closed:
                    copier.stdin.close()
            try:
                copy_stdout, copy_stderr = copier.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                copier.kill()
                copier.communicate()
                raise
            if copier.returncode:
                raise RuntimeError("warm sandbox source copy failed: " +
                                   copy_stderr.decode("utf-8", errors="replace")[:300])
            run_command = build_exec_command(container, command, docker_python)
            return self._docker(run_command, timeout=timeout_seconds, check=False)
        finally:
            self._docker(["docker", "rm", "-f", container], check=False)
            self._schedule_refill()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            containers, self._idle = self._idle, []
            refill_thread = self._refill_thread
            self._lock.notify_all()
        if refill_thread is not None:
            refill_thread.join()
        for container in containers:
            self._docker(["docker", "rm", "-f", container], check=False)


_POOLS: dict[str, DockerSandboxPool] = {}
_POOLS_LOCK = threading.Lock()


def get_warm_pool(image: str) -> DockerSandboxPool:
    with _POOLS_LOCK:
        pool = _POOLS.get(image)
        if pool is None:
            pool = DockerSandboxPool(image)
            _POOLS[image] = pool
        return pool


def _close_pools() -> None:
    with _POOLS_LOCK:
        pools = list(_POOLS.values())
        _POOLS.clear()
    for pool in pools:
        pool.close()


atexit.register(_close_pools)
