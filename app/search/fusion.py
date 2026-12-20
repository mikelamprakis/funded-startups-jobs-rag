"""Reciprocal Rank Fusion (Cormack, Clarke and Büttcher, 2009).

Each passage scores sum over lists of 1 / (k + rank), with one-based ranks. A passage missing
from a list contributes nothing for that list. Only ranks are used, never raw scores, so BM25
scores and cosine similarities (which are on different scales) can be combined safely. A larger
k flattens the difference between rank 1 and rank 10; k = 60 is the value from the paper.
Ties are broken by passage id so the order is deterministic.
"""

from __future__ import annotations


def rrf(lists: dict[str, list[dict]], k: int) -> list[dict]:
    # Sum 1 / (k + rank) over every list a passage appears in, keeping each contribution for the
    # trace. Found high in several lists beats found top in one. Ties break on passage ID.
    by_passage: dict[str, dict] = {}
    for list_name, candidates in lists.items():
        for candidate in candidates:
            entry = by_passage.setdefault(candidate["passage_id"], {
                "passage_id": candidate["passage_id"], "vacancy_id": candidate["vacancy_id"],
                "raw": 0.0, "contributions": []})
            part = 1.0 / (k + candidate["rank"])
            entry["raw"] += part
            entry["contributions"].append({"list": list_name, "rank": candidate["rank"], "part": round(part, 6)})
    fused = sorted(by_passage.values(), key=lambda entry: (-entry["raw"], entry["passage_id"]))
    for rank, entry in enumerate(fused, start=1):
        entry["rank"] = rank
        entry["score"] = round(entry.pop("raw"), 6)
    return fused
