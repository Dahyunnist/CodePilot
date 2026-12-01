"""Check synthetic CP12 fixtures against baseline and local manual oracle."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "evals" / "synthetic_cp12"
MANIFEST = DATASET / "manifest.json"
PRIVATE_GOLD = DATASET / "private_gold"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_tests(workspace: Path) -> int:
    env = os.environ.copy()
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    repo_path = str(workspace / "repo")
    existing_pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = repo_path if not existing_pythonpath else repo_path + os.pathsep + existing_pythonpath
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_issue.py"],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return result.returncode


def run(output: Path) -> dict:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    fixtures = manifest.get("fixtures")
    if manifest.get("synthetic_only") is not True or manifest.get("blind") is not False:
        raise ValueError("manifest must declare public non-blind synthetic fixtures")
    if not isinstance(fixtures, list) or len(fixtures) != 12 or manifest.get("fixture_count") != 12:
        raise ValueError("manifest must contain exactly 12 fixtures")
    ids = [item.get("fixture_id") for item in fixtures]
    if len(set(ids)) != 12 or any(not isinstance(item, str) for item in ids):
        raise ValueError("fixture ids must be unique strings")

    output_rows = []
    temp_parent = ROOT / ".tmp"
    temp_parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cp12-scripted-", dir=temp_parent) as temp_name:
        temp_root = Path(temp_name).resolve()
        for record in fixtures:
            fixture_id = record["fixture_id"]
            public_root = (DATASET / record["issue_path"]).parent.resolve()
            if DATASET not in public_root.parents:
                raise ValueError(f"unsafe fixture path: {fixture_id}")
            issue = DATASET / record["issue_path"]
            source = DATASET / record["source_path"]
            tests = DATASET / record["tests_path"]
            for path, key in ((issue, "issue_sha256"), (source, "source_sha256"), (tests, "tests_sha256")):
                if not path.is_file() or sha256(path) != record.get(key):
                    raise ValueError(f"frozen input hash mismatch: {fixture_id}:{key}")

            workspace = temp_root / fixture_id
            shutil.copytree(public_root, workspace)
            baseline_code = run_tests(workspace)
            gold = PRIVATE_GOLD / fixture_id / "solution.py"
            if not gold.is_file():
                raise ValueError(f"local manual oracle missing: {fixture_id}")
            if gold.resolve() == source.resolve() or not gold.read_text(encoding="utf-8").strip():
                raise ValueError(f"invalid local manual oracle: {fixture_id}")
            shutil.copyfile(gold, workspace / "repo" / "solution.py")
            oracle_code = run_tests(workspace)
            output_rows.append(
                {
                    "fixture_id": fixture_id,
                    "category": record["category"],
                    "baseline_expected_failure": baseline_code != 0,
                    "baseline_exit_code": baseline_code,
                    "manual_oracle_expected_pass": oracle_code == 0,
                    "manual_oracle_exit_code": oracle_code,
                }
            )

    baseline_failures = sum(row["baseline_expected_failure"] for row in output_rows)
    oracle_passes = sum(row["manual_oracle_expected_pass"] for row in output_rows)
    passed = baseline_failures == oracle_passes == 12
    report = {
        "schema_version": 1,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "suite_id": manifest["suite_id"],
        "manifest_sha256": sha256(MANIFEST),
        "status": "passed" if passed else "failed",
        "evaluation_type": "synthetic_public_oracle_calibration_not_agent_evaluation",
        "synthetic_only": True,
        "blind": False,
        "fixture_count": len(output_rows),
        "baseline_red": baseline_failures,
        "manual_oracle_green": oracle_passes,
        "model_calls": 0,
        "agent_success_rate": None,
        "live_model_metrics": None,
        "cases": output_rows,
        "sample_boundary": "12 public synthetic fixtures; oracle source is local and manually authored; no generalization claim.",
    }
    if output.exists():
        raise FileExistsError(f"refusing to overwrite existing report: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "reports" / "cp12-synthetic-oracle-calibration-2026-12-01.json")
    args = parser.parse_args()
    report = run(args.output.resolve())
    summary = {key: report[key] for key in ("status", "evaluation_type", "fixture_count", "baseline_red", "manual_oracle_green", "model_calls", "agent_success_rate", "live_model_metrics")}
    summary["report"] = str(args.output.resolve())
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
