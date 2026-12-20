"""Query expansion and Reciprocal Rank Fusion (app/search/expand.py, app/search/fusion.py)."""

from app.search.expand import expand
from app.search.fusion import rrf


def test_rrf_matches_hand_computation_and_keeps_provenance():
    lists = {
        "bm25:q0": [{"rank": 1, "passage_id": "a", "vacancy_id": "v1"}, {"rank": 2, "passage_id": "b", "vacancy_id": "v2"}],
        "dense:q0": [{"rank": 1, "passage_id": "b", "vacancy_id": "v2"}, {"rank": 2, "passage_id": "c", "vacancy_id": "v3"}],
    }
    fused = rrf(lists, k=60)
    assert [item["passage_id"] for item in fused] == ["b", "a", "c"]
    assert fused[0]["score"] == round(1 / 62 + 1 / 61, 6)
    assert fused[1]["score"] == round(1 / 61, 6) and fused[2]["score"] == round(1 / 62, 6)
    assert [contribution["list"] for contribution in fused[0]["contributions"]] == ["bm25:q0", "dense:q0"]
    assert [item["rank"] for item in fused] == [1, 2, 3]


def test_expansion_keeps_original_identifiers_and_caps_variants():
    expansion = expand("Kafka and node.js transaction processing, event-driven systems, reliability and payments", 2)
    assert expansion.variants[0].id == "q0" and expansion.variants[0].source == "original"
    assert len(expansion.variants) == 3  # original + cap of 2
    for variant in expansion.variants:
        assert "Kafka" in variant.text and "node.js" in variant.text
    assert len({variant.text for variant in expansion.variants}) == len(expansion.variants)


def test_expansion_prefers_responsibilities_over_job_family():
    expansion = expand("senior backend roles doing reliability work", 1)
    assert [variant.source for variant in expansion.variants] == ["original", "reliability"]


def test_expansion_with_no_matching_rule_returns_only_the_original():
    expansion = expand("account executive", 3)
    assert [variant.id for variant in expansion.variants] == ["q0"] and expansion.status == "ok"
