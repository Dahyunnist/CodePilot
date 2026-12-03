"""Fail-closed, no-model preflight for a frozen 12-fixture live evaluation."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_FIXTURE_FIELDS = {"fixture_id", "source", "source_sha256", "input_path", "expected_tests_path"}
_MANIFEST_FIELDS = {"schema_version", "fixtures", "manifest_sha256"}
_LEDGER_FIELDS = {"schema_version", "currency", "budget_limit_usd", "spent_usd", "reserved_usd"}


def _digest(value: Any) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def preflight(manifest: Any, fixture_root: Path, ledger_contract: Any) -> dict[str, Any]:
    """Check fixture file/hash presence and ledger shape; never read ledger balances."""
    blockers: list[str] = []
    if not isinstance(manifest, dict) or set(manifest) != _MANIFEST_FIELDS:
        blockers.append("manifest:missing_or_unknown_fields")
        fixtures = []
    else:
        fixtures = manifest.get("fixtures")
        if not isinstance(fixtures, list):
            fixtures = []
            blockers.append("manifest:fixtures_not_a_list")
        elif manifest.get("manifest_sha256") != _digest({k: v for k, v in manifest.items() if k != "manifest_sha256"}):
            blockers.append("manifest:sha256_mismatch")

    if len(fixtures) != 12:
        blockers.append("fixtures:expected_exactly_12")
    seen: set[str] = set()
    for index, fixture in enumerate(fixtures):
        prefix = f"fixture[{index}]"
        if not isinstance(fixture, dict) or set(fixture) != _FIXTURE_FIELDS:
            blockers.append(f"{prefix}:fields_invalid")
            continue
        fixture_id = fixture.get("fixture_id")
        if not isinstance(fixture_id, str) or not fixture_id.strip() or fixture_id in seen:
            blockers.append(f"{prefix}:id_missing_or_duplicate")
        else:
            seen.add(fixture_id)
        if not isinstance(fixture.get("source_sha256"), str) or not _SHA256.fullmatch(fixture["source_sha256"]):
            blockers.append(f"{prefix}:source_sha256_invalid")
        for key in ("input_path", "expected_tests_path"):
            relative = fixture.get(key)
            if not isinstance(relative, str) or not relative or Path(relative).is_absolute() or ".." in Path(relative).parts:
                blockers.append(f"{prefix}:{key}_unsafe_or_missing")
                continue
            target = fixture_root / relative
            if not target.is_file():
                blockers.append(f"{prefix}:{key}_missing")
            elif key == "input_path" and hashlib.sha256(target.read_bytes()).hexdigest() != fixture.get("source_sha256"):
                blockers.append(f"{prefix}:source_sha256_mismatch")

    if not isinstance(ledger_contract, dict) or set(ledger_contract) != _LEDGER_FIELDS:
        blockers.append("ledger:contract_missing_or_invalid")
    else:
        blockers.append("ledger:balance_not_authorized_for_read")

    return {
        "status": "ready" if not blockers else "blocked",
        "fixture_count": len(fixtures),
        "unique_fixture_count": len(seen),
        "blockers": list(dict.fromkeys(blockers)),
        "model_calls": 0,
        "ledger_values_read": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--fixture-root", type=Path, required=True)
    parser.add_argument("--ledger-contract", type=Path, required=True)
    args = parser.parse_args()
    result = preflight(
        json.loads(args.manifest.read_text(encoding="utf-8")),
        args.fixture_root,
        json.loads(args.ledger_contract.read_text(encoding="utf-8")),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "ready" else 2


if __name__ == "__main__":
    raise SystemExit(main())
