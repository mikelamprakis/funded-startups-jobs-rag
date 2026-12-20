"""Labelled queries and ranking metrics.

Labels live in `data/demo/queries.json` (format described in that file). Metrics work on the
ranked list of vacancy IDs a search returns:

- relevant = grade >= RELEVANT_GRADE (2). Grade 1 ("partly") counts only towards nDCG.
- Recall@k    = relevant vacancies in the top k / all relevant vacancies
- Precision@k = relevant vacancies in the top k / k
- nDCG@k      = DCG@k / ideal DCG@k, where DCG@k = sum over positions i = 1..k of
                (2^grade - 1) / log2(i + 1). Unlabelled vacancies count as grade 0.
- evidence    = every expected passage text appears in an excerpt of the expected vacancy's card
- leaked      = vacancies that must be excluded but were returned
"""

from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path

QUERIES_FILE = Path(__file__).resolve().parents[2] / "data" / "demo" / "queries.json"
RELEVANT_GRADE = 2


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


@lru_cache
def load_queries(path: Path = QUERIES_FILE) -> tuple[dict, ...]:
    data = json.loads(path.read_text())
    return tuple(data["queries"])


def find_query(text: str | None = None, query_id: str | None = None) -> dict | None:
    for labelled in load_queries():
        if (query_id and labelled["id"] == query_id) or (text and _norm(labelled["query"]) == _norm(text)):
            return labelled
    return None


def dcg(grades: list[int], k: int) -> float:
    return sum((2**grade - 1) / math.log2(position + 1) for position, grade in enumerate(grades[:k], start=1))


def ndcg_at_k(ranked: list[str], labels: dict[str, int], k: int) -> float | None:
    ideal = dcg(sorted(labels.values(), reverse=True), k)
    if ideal == 0:
        return None  # no relevant vacancy exists: nDCG is undefined
    return dcg([labels.get(vacancy_id, 0) for vacancy_id in ranked], k) / ideal


def gains_at_k(ranked: list[str], labels: dict[str, int], k: int) -> list[dict]:
    """Per-position breakdown, used to show the nDCG sum step by step."""
    return [{"position": position, "vacancy_id": vacancy_id, "grade": labels.get(vacancy_id, 0),
             "discount": round(math.log2(position + 1), 3),
             "gain": round((2 ** labels.get(vacancy_id, 0) - 1) / math.log2(position + 1), 3)}
            for position, vacancy_id in enumerate(ranked[:k], start=1)]


def evaluate(results: list[dict], label: dict, ks: tuple[int, ...] = (3, 5, 10)) -> dict:
    labels: dict[str, int] = label.get("labels", {})
    ranked = [card["vacancy_id"] for card in results]
    relevant = {vacancy_id for vacancy_id, grade in labels.items() if grade >= RELEVANT_GRADE}
    scores: dict = {"relevant": sorted(relevant)}
    for k in ks:
        hits = len(relevant & set(ranked[:k]))
        scores[f"recall@{k}"] = round(hits / len(relevant), 3) if relevant else None
        scores[f"precision@{k}"] = round(hits / k, 3)
        ndcg = ndcg_at_k(ranked, labels, k)
        scores[f"ndcg@{k}"] = round(ndcg, 3) if ndcg is not None else None
    first = next((position for position, vacancy_id in enumerate(ranked, start=1) if vacancy_id in relevant), None)
    scores["first_relevant_rank"] = first
    scores["reciprocal_rank"] = round(1 / first, 3) if first else 0.0
    cards = {card["vacancy_id"]: card for card in results}
    evidence = []
    for expected in label.get("expected_evidence", []):
        card = cards.get(expected["vacancy_id"])
        found = bool(card) and any(expected["contains"] in excerpt["text"] for excerpt in card["excerpts"])
        evidence.append({**expected, "found": found})
    scores["evidence"] = evidence
    scores["all_evidence_found"] = all(item["found"] for item in evidence) if evidence else None
    scores["leaked"] = [vacancy_id for vacancy_id in label.get("must_exclude", []) if vacancy_id in cards]
    if label.get("expect_empty"):
        scores["empty_as_expected"] = not ranked
    scores["ideal_dcg@5"] = round(dcg(sorted(labels.values(), reverse=True), 5), 3)
    scores["gains@5"] = gains_at_k(ranked, labels, 5)
    return scores
