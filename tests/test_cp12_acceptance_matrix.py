from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_acceptance_matrix_matches_r6_evidence_and_preserves_limits():
    matrix = (ROOT / "docs/learning/acceptance-matrix-2026-12-02.md").read_text(encoding="utf-8")
    report = (ROOT / "reports/cp12-live-model-2026-12-03.json").read_text(encoding="utf-8")
    assert "2/12 Agent 成功、9 模型失败、1 预算拦截" in matrix
    assert "12/12 fixture tests 通过" in matrix
    assert "后续运行需重新预检" in matrix
    assert "completed_with_failures" in report
    assert '"estimated_cost_cny": 0.523845' in report
    assert "无 live runner、无真实" not in matrix
    assert "不代表生产泛化" in matrix
