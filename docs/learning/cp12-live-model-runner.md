# CP12 live-model runner

`scripts/run_cp12_real_model.py` runs 12 frozen public synthetic fixtures through the real `Agent` and `ToolRegistry`. It never reads `evals/synthetic_cp12/private_gold/`; that directory stays local and is not sent to DeepSeek. The suite is public and non-blind, so test-pass rate is not gold accuracy or production generalization.

Before any inference request, the runner checks the frozen public-input hashes, confirms all 12 baselines fail, requires the approved `api.deepseek.com` host, and reads the live CNY balance endpoint. A failed balance check, balance below the full-run reserve, or cap violation stops the run before the affected request. The user-authorized run cap is CNY 10. Each fixture has a 12,000-token cap. At conservative Flash peak list prices, with USD converted at ¥7.5, full-run reserve is CNY 1.296; the estimate ignores cached-input discounts. Observed cost uses provider token counts and the same price estimate. The legacy model name remains accepted and bills at Flash price.

Pricing source: <https://api-docs.deepseek.com/quick_start/pricing/>. Balance endpoint and response schema: <https://api-docs.deepseek.com/api/get-user-balance/>.

The report stores fixture IDs and public hashes, baseline/test outcomes, step and token counts, elapsed time, `suggest_tests` time, patch hashes, and estimated cost. It omits prompts, source text, diffs, test output, gold, credentials, and absolute paths.

## Run

Use the Python environment with the project dependencies installed. Keep the existing local `.env` outside the published worktree:

```powershell
Set-Location E:\job\codepilot-release-cp4-next-20261130
python -m pytest tests\test_cp12_real_model_budget.py tests\test_cp12_agent_mock_preflight.py tests\test_cp12_synthetic_harness.py tests\test_cp12_scripted_summary.py -q -p no:cacheprovider
$env:CODEPILOT_DOTENV = 'E:\job\codepilot-lite\.env'
python scripts\run_cp12_real_model.py --output reports\cp12-live-model-2026-12-02.json
```

The second command makes live model calls. It runs only after the local balance preflight passes. Review the sanitized report and the final CNY estimate before sharing results.
