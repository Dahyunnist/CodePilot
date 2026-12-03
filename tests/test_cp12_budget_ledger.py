import json

import pytest

from scripts import build_cp12_budget_ledger as builder


def _write_inputs(tmp_path, *, previous_cost="1.0"):
    source = tmp_path / "amount.csv"
    source.write_text(
        "user_id,start_time_iso,end_time_iso,model,name,api_key_name,api_key,type,price,amount\n"
        "u,2026-10-19T00:00:00+08:00,2026-10-20T00:00:00+08:00,m,m,codepilot-lite,SECRET_SENTINEL,input_cache_hit_tokens,0.1,10\n"
        "u,2026-10-19T00:00:00+08:00,2026-10-20T00:00:00+08:00,m,m,codepilot-lite,SECRET_SENTINEL,input_cache_miss_tokens,0.2,10\n"
        "u,2026-10-19T00:00:00+08:00,2026-10-20T00:00:00+08:00,m,m,codepilot-lite,SECRET_SENTINEL,output_tokens,0.3,2\n"
        "u,2026-10-19T00:00:00+08:00,2026-10-20T00:00:00+08:00,m,m,codepilot-lite,SECRET_SENTINEL,request_count,,3\n"
        "u,2026-10-19T00:00:00+08:00,2026-10-20T00:00:00+08:00,m,m,other,OTHER_KEY,input_cache_miss_tokens,9,999\n",
        encoding="utf-8",
    )
    prior = tmp_path / "prior.json"
    prior.write_text(json.dumps({"estimated_cost_cny": previous_cost}), encoding="utf-8")
    root = tmp_path / "repo"
    (root / "reports").mkdir(parents=True)
    builder.ROOT = root
    return source, prior, root / "reports" / "cp12-budget-ledger.local.json"


def test_ledger_scopes_alias_and_never_exports_api_key_column(tmp_path):
    source, prior, output = _write_inputs(tmp_path)

    ledger = builder.build_ledger(source, prior, output)

    assert ledger["historical_spend_cny"] == pytest.approx(3.6)
    assert ledger["previous_cp12_run_cny"] == pytest.approx(1.0)
    assert ledger["remaining_cap_cny"] == pytest.approx(25.4)
    assert ledger["usage_summary"]["request_count"] == 3
    assert "api_key" not in output.read_text(encoding="utf-8")
    assert "SECRET_SENTINEL" not in output.read_text(encoding="utf-8")
    assert "OTHER_KEY" not in output.read_text(encoding="utf-8")


def test_ledger_fails_when_historical_spend_cannot_cover_full_reserve(tmp_path):
    source, prior, output = _write_inputs(tmp_path, previous_cost="26.0")

    with pytest.raises(ValueError, match="insufficient cap"):
        builder.build_ledger(source, prior, output)

    assert not output.exists()
