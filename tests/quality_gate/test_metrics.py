"""The measuring stick itself (app/evaluation/metrics.py): nDCG, recall, precision, evidence and leaks
checked against hand-worked numbers, so the benchmark's scores can be trusted."""

from app.evaluation.metrics import evaluate, ndcg_at_k


# nDCG computed by hand for two rankings of the same six jobs; the code must give the same
# numbers. A perfect ranking scores 1.0, and a query with no relevant job gives None, not 0.
def test_ndcg_matches_a_hand_worked_example():
    labels = {"ledger": 3, "tally": 2, "moss": 2, "sre": 1, "bright": 0, "front": 0}
    full = ["bright", "tally", "ledger", "front", "moss", "sre"]
    expanded = ["tally", "bright", "moss", "ledger", "front", "sre"]
    assert round(ndcg_at_k(full, labels, 5), 3) == 0.605
    assert round(ndcg_at_k(expanded, labels, 5), 3) == 0.694
    assert ndcg_at_k(["ledger", "tally", "moss", "sre"], labels, 5) == 1.0
    assert ndcg_at_k(full, {"x": 0}, 5) is None  # nothing relevant: undefined, not zero


# A tiny made-up result list with a known answer: 1 of the 2 relevant jobs found (recall 0.5),
# 1 relevant job in the top 3 (precision 1/3), the expected quote is shown, and the job that
# must be excluded is reported as a leak.
def test_evaluate_reports_recall_precision_evidence_and_leaks():
    results = [
        {"vacancy_id": "a", "excerpts": [{"text": "We reconcile ledgers daily."}]},
        {"vacancy_id": "b", "excerpts": [{"text": "Marketing copy."}]},
        {"vacancy_id": "stale", "excerpts": [{"text": "old"}]},
    ]
    label = {"labels": {"a": 3, "c": 2, "b": 0},
             "expected_evidence": [{"vacancy_id": "a", "contains": "reconcile ledgers"}],
             "must_exclude": ["stale"]}
    scores = evaluate(results, label)
    assert scores["recall@10"] == 0.5 and scores["precision@3"] == round(1 / 3, 3)
    assert scores["first_relevant_rank"] == 1 and scores["all_evidence_found"] is True
    assert scores["leaked"] == ["stale"]
