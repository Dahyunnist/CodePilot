"""Repeated local cold-container versus webhook warm-pool benchmark.

The benchmark never pulls images, calls a model, or writes to an external service.
It records timing and exit codes only; temporary source snapshots are retained.
"""

from __future__ import annotations

import argparse
import io
import json
import statistics
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from codepilot.docker_sandbox_pool import DockerSandboxPool
from codepilot.tools.execute import run_tests


IMAGE = "codepilot-runner:0.1"
ROUNDS = 5
TIMEOUT_SECONDS = 120


def _run(args: list[str], *, cwd: Path = ROOT) -> str:
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                             timeout=30, check=False, shell=False)
    if result.returncode:
        raise RuntimeError(f"command failed ({Path(args[0]).name}, exit {result.returncode})")
    return result.stdout.strip()


def _make_snapshot(destination: Path) -> int:
    archive = subprocess.run(["git", "archive", "--format=tar", "HEAD"], cwd=ROOT,
                             capture_output=True, timeout=60, check=False, shell=False)
    if archive.returncode:
        raise RuntimeError("could not create tracked source snapshot")
    destination.mkdir(parents=True, exist_ok=False)
    with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as source:
        members = source.getmembers()
        for member in members:
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise RuntimeError("source snapshot contains an unsafe path")
        source.extractall(destination, members=members, filter="data")
    fixture = destination / "tests" / "test_sandbox_pool_benchmark_smoke.py"
    fixture.write_text(
        "def test_benchmark_smoke():\n"
        "    assert sum(range(1000)) == 499500\n",
        encoding="utf-8",
    )
    return sum(path.stat().st_size for path in destination.rglob("*") if path.is_file())


def _sample_cold(repo: Path) -> dict:
    started = time.perf_counter()
    result = run_tests(
        repo,
        [sys.executable, "-m", "pytest", "tests/test_sandbox_pool_benchmark_smoke.py", "-q"],
        timeout_seconds=TIMEOUT_SECONDS,
        execution_mode="docker",
        docker_image=IMAGE,
    )
    elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
    return {"elapsed_ms": elapsed_ms, "ok": result.ok, "exit_code": result.exit_code,
            "error_type": result.error_type}


def _sample_warm(pool: DockerSandboxPool, repo: Path) -> dict:
    started = time.perf_counter()
    result = pool.run(
        repo,
        [sys.executable, "-m", "pytest", "tests/test_sandbox_pool_benchmark_smoke.py", "-q"],
        docker_python="python",
        timeout_seconds=TIMEOUT_SECONDS,
    )
    elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
    return {"elapsed_ms": elapsed_ms, "ok": result.returncode == 0,
            "exit_code": result.returncode}


def _summary(samples: list[dict]) -> dict:
    values = [sample["elapsed_ms"] for sample in samples]
    ordered = sorted(values)
    p95_index = max(0, int(0.95 * len(ordered) + 0.999999) - 1)
    return {
        "runs": len(values),
        "all_passed": all(sample["ok"] for sample in samples),
        "median_ms": round(statistics.median(values), 3),
        "p95_nearest_rank_ms": round(ordered[p95_index], 3),
        "min_ms": min(values),
        "max_ms": max(values),
        "samples": samples,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "docs" / "learning" / "docker-sandbox-pool-benchmark-2026-12-08.json",
    )
    args = parser.parse_args()
    output = args.output if args.output.is_absolute() else ROOT / args.output
    if output.exists():
        raise FileExistsError(f"refusing to overwrite benchmark report: {output}")

    run_id = uuid.uuid4().hex[:12]
    snapshot_path = ROOT / ".tmp" / f"sandbox-pool-benchmark-{run_id}" / "repo"
    snapshot_bytes = _make_snapshot(snapshot_path)
    image_id = _run(["docker", "image", "inspect", IMAGE, "--format", "{{.Id}}"])
    docker_version = _run(["docker", "version", "--format", "{{.Server.Version}}"])
    source_sha = _run(["git", "rev-parse", "HEAD"])

    cold_samples = [_sample_cold(snapshot_path) for _ in range(ROUNDS)]
    if not all(sample["ok"] for sample in cold_samples):
        raise RuntimeError("cold-container smoke test failed; warm benchmark not run")

    pool_started = time.perf_counter()
    pool = DockerSandboxPool(IMAGE)
    pool_startup_ms = round((time.perf_counter() - pool_started) * 1000, 3)
    try:
        warm_samples = [_sample_warm(pool, snapshot_path) for _ in range(ROUNDS)]
    finally:
        pool.close()
    if not all(sample["ok"] for sample in warm_samples):
        raise RuntimeError("warm-pool smoke test failed")

    cold = _summary(cold_samples)
    warm = _summary(warm_samples)
    report = {
        "schema_version": 1,
        "status": "passed",
        "benchmark": "cold disposable Docker container vs one-use warm sandbox pool",
        "synthetic_smoke_test_only": True,
        "model_calls": 0,
        "network_calls_from_containers": 0,
        "source_commit": source_sha,
        "docker_server_version": docker_version,
        "image": IMAGE,
        "image_id": image_id,
        "rounds_per_mode": ROUNDS,
        "timeout_seconds_per_run": TIMEOUT_SECONDS,
        "snapshot_bytes_including_smoke_fixture": snapshot_bytes,
        "retained_snapshot_path": str(snapshot_path),
        "warm_pool_startup_ms_excluded_from_per_run_samples": pool_startup_ms,
        "cold_disposable_container": cold,
        "warm_pool": warm,
        "median_change_percent_warm_vs_cold": round(
            (warm["median_ms"] / cold["median_ms"] - 1) * 100, 2),
        "interpretation": (
            "Local synthetic one-test smoke only. Includes source bind mount on cold path and "
            "snapshot streaming on warm path. Does not establish production workload throughput."
        ),
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "report": str(output),
                      "cold_median_ms": cold["median_ms"],
                      "warm_median_ms": warm["median_ms"],
                      "pool_startup_ms": pool_startup_ms,
                      "snapshot_bytes": snapshot_bytes,
                      "source_commit": source_sha}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
