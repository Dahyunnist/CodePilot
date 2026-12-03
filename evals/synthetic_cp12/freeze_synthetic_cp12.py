"""Materialize public synthetic CP12 fixtures and hash their inputs."""

from __future__ import annotations

import hashlib
import argparse
import json
import re
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parent
CASES_PATH = ROOT / "cases.json"
PUBLIC_ROOT = ROOT / "public_cases"
MANIFEST_PATH = ROOT / "manifest.json"
ID_PATTERN = re.compile(r"^synthetic-[0-9]{2}-[a-z0-9-]+$")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--refresh", action="store_true", help="replace only generated public fixture files")
    args = parser.parse_args()
    source = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    if source.get("schema_version") != 1 or source.get("synthetic_only") is not True:
        raise SystemExit("invalid synthetic case source")
    fixtures = source.get("fixtures")
    if not isinstance(fixtures, list) or len(fixtures) != 12:
        raise SystemExit("expected exactly 12 fixtures")
    if PUBLIC_ROOT.exists() or MANIFEST_PATH.exists():
        if not args.refresh:
            raise SystemExit("frozen output exists; pass --refresh to replace generated fixture files")
        if PUBLIC_ROOT.is_symlink() or PUBLIC_ROOT.parent.resolve() != ROOT.resolve():
            raise SystemExit("unsafe public fixture directory; refusing refresh")
        if PUBLIC_ROOT.exists():
            shutil.rmtree(PUBLIC_ROOT)
        if MANIFEST_PATH.exists():
            if MANIFEST_PATH.is_symlink() or MANIFEST_PATH.parent.resolve() != ROOT.resolve():
                raise SystemExit("unsafe manifest path; refusing refresh")
            MANIFEST_PATH.unlink()

    records = []
    seen: set[str] = set()
    for fixture in fixtures:
        fixture_id = fixture.get("id")
        if not isinstance(fixture_id, str) or not ID_PATTERN.fullmatch(fixture_id) or fixture_id in seen:
            raise SystemExit("invalid or duplicate fixture id")
        seen.add(fixture_id)
        for field in ("issue", "before", "tests", "category"):
            if not isinstance(fixture.get(field), str) or not fixture[field]:
                raise SystemExit(f"{fixture_id}: missing {field}")

        case_root = PUBLIC_ROOT / fixture_id
        repo = case_root / "repo"
        tests = case_root / "tests"
        repo.mkdir(parents=True)
        tests.mkdir()
        issue_bytes = (fixture["issue"].rstrip() + "\n").encode("utf-8")
        before_bytes = fixture["before"].encode("utf-8")
        tests_bytes = fixture["tests"].encode("utf-8")
        (case_root / "issue.md").write_bytes(issue_bytes)
        (repo / "solution.py").write_bytes(before_bytes)
        (tests / "test_issue.py").write_bytes(tests_bytes)
        records.append(
            {
                "fixture_id": fixture_id,
                "category": fixture["category"],
                "issue_path": f"public_cases/{fixture_id}/issue.md",
                "source_path": f"public_cases/{fixture_id}/repo/solution.py",
                "tests_path": f"public_cases/{fixture_id}/tests/test_issue.py",
                "issue_sha256": sha256(issue_bytes),
                "source_sha256": sha256(before_bytes),
                "tests_sha256": sha256(tests_bytes),
            }
        )
    manifest = {
        "schema_version": 1,
        "suite_id": source["suite_id"],
        "synthetic_only": True,
        "blind": False,
        "oracle_source": "local_manual_gold_not_in_manifest",
        "fixture_count": len(records),
        "fixtures": records,
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": "frozen", "fixture_count": len(records), "manifest": str(MANIFEST_PATH)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
