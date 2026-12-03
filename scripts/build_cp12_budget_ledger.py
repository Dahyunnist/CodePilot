"""Build an ignored, local CP12 CNY ledger without exposing API key columns."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.run_cp12_real_model import CAP_CNY, TOTAL_RESERVE_CNY, ROOT

DEFAULT_OUTPUT = ROOT / "reports" / "cp12-budget-ledger.local.json"
TOKEN_TYPES = {"input_cache_hit_tokens", "input_cache_miss_tokens", "output_tokens"}


def build_ledger(usage_csv: Path, prior_report: Path, output: Path,
                 *, key_alias: str = "codepilot-lite", cap_cny: Decimal = Decimal("30")) -> dict:
    usage_csv = usage_csv.resolve(strict=True)
    prior_report = prior_report.resolve(strict=True)
    output = output.resolve()
    reports_dir = (ROOT / "reports").resolve()
    if output.parent != reports_dir or not output.name.endswith(".local.json"):
        raise ValueError("budget ledger output must be an ignored reports/*.local.json file")
    if output.exists():
        raise FileExistsError("refusing to overwrite local budget ledger")

    historical = Decimal("0")
    usage = {name: 0 for name in TOKEN_TYPES}
    requests = 0
    starts: list[str] = []
    ends: list[str] = []
    with usage_csv.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        headers = next(reader, [])
        required = {"api_key_name", "type", "price", "amount", "start_time_iso", "end_time_iso"}
        if not required.issubset(headers):
            raise ValueError("usage export is missing required accounting columns")
        index = {name: headers.index(name) for name in required}
        for row in reader:
            if len(row) != len(headers) or row[index["api_key_name"]] != key_alias:
                continue
            kind = row[index["type"]]
            if kind == "request_count":
                try:
                    requests += int(row[index["amount"]])
                except ValueError as exc:
                    raise ValueError("request count is invalid") from exc
                continue
            if kind not in TOKEN_TYPES:
                raise ValueError("usage export contains an unsupported billable type")
            try:
                price = Decimal(row[index["price"]])
                amount = Decimal(row[index["amount"]])
            except InvalidOperation as exc:
                raise ValueError("token usage amount or rate is invalid") from exc
            if not price.is_finite() or not amount.is_finite() or price < 0 or amount < 0:
                raise ValueError("token usage amount or rate must be finite and nonnegative")
            historical += price * amount
            usage[kind] += int(amount)
            starts.append(row[index["start_time_iso"]])
            ends.append(row[index["end_time_iso"]])

    if not requests or not historical:
        raise ValueError("no billable usage found for the requested alias")
    prior = json.loads(prior_report.read_text(encoding="utf-8"))
    try:
        previous_run = Decimal(str(prior["estimated_cost_cny"]))
    except (KeyError, InvalidOperation) as exc:
        raise ValueError("prior run report has no valid CNY estimate") from exc
    if not previous_run.is_finite() or previous_run < 0:
        raise ValueError("prior run estimate must be finite and nonnegative")

    remaining = cap_cny - historical - previous_run
    if remaining <= 0 or remaining < Decimal(str(TOTAL_RESERVE_CNY)):
        raise ValueError("historical spend leaves insufficient cap for the full CP12 reserve")
    ledger = {
        "schema_version": 1,
        "currency": "CNY",
        "project_cap_cny": float(cap_cny),
        "historical_spend_cny": float(historical),
        "previous_cp12_run_cny": float(previous_run),
        "remaining_cap_cny": float(remaining),
        "completed_runs": [],
        "pending_run": None,
        "usage_summary": {
            "key_alias": key_alias,
            "request_count": requests,
            **usage,
        },
        "sources": [
            {
                "kind": "provider_usage_export",
                "file": usage_csv.name,
                "period_start": min(starts),
                "period_end_exclusive": max(ends),
                "sha256": hashlib.sha256(usage_csv.read_bytes()).hexdigest(),
            },
            {
                "kind": "prior_cp12_live_run",
                "file": prior_report.name,
                "sha256": hashlib.sha256(prior_report.read_bytes()).hexdigest(),
            },
        ],
        "note": "Local-only ledger. API key fields, prompts, gold, and live balance are excluded.",
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return ledger


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--usage-csv", type=Path, required=True)
    parser.add_argument("--prior-run-report", type=Path, required=True)
    parser.add_argument("--key-alias", default="codepilot-lite")
    parser.add_argument("--cap-cny", type=Decimal, default=Decimal(str(CAP_CNY)))
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    try:
        ledger = build_ledger(args.usage_csv, args.prior_run_report, args.output,
                              key_alias=args.key_alias, cap_cny=args.cap_cny)
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
        return 2
    print(json.dumps({
        "status": "passed",
        "request_count": ledger["usage_summary"]["request_count"],
        "historical_spend_cny": ledger["historical_spend_cny"],
        "previous_cp12_run_cny": ledger["previous_cp12_run_cny"],
        "remaining_cap_cny": ledger["remaining_cap_cny"],
        "full_run_reserve_cny": round(TOTAL_RESERVE_CNY, 6),
        "output": args.output.name,
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
