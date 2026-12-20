"""BM25 scoring and the tokenizer (app/retrieval/bm25.py): checked against hand-computed numbers."""

import math

from app.retrieval.bm25 import BM25Index, tokenize


def test_bm25_matches_hand_computed_okapi_score():
    docs = {"a": "kafka kafka ledger", "b": "ledger react", "c": "react typescript css"}
    index = BM25Index(docs, k1=1.2, b=0.75)
    n, avgdl = 3, (3 + 2 + 3) / 3
    idf = math.log(1 + (n - 1 + 0.5) / (1 + 0.5))  # "kafka" appears in one doc
    tf, dl = 2, 3
    expected = idf * tf * 2.2 / (tf + 1.2 * (1 - 0.75 + 0.75 * dl / avgdl))
    hits = index.search("kafka", 10)
    assert [hit.passage_id for hit in hits] == ["a"]
    assert math.isclose(hits[0].score, expected, rel_tol=1e-9)


def test_bm25_eligible_subset_keeps_global_statistics():
    index = BM25Index({"a": "ledger kafka", "b": "ledger", "c": "frontend"})
    full = {hit.passage_id: hit.score for hit in index.search("ledger", 10)}
    sub = index.search("ledger", 10, eligible={"b"})
    assert [hit.passage_id for hit in sub] == ["b"] and sub[0].score == full["b"]


def test_tokenizer_stems_and_keeps_tech_tokens():
    assert tokenize("Reconciling transactions") == tokenize("reconcile transaction")
    assert "c++" in tokenize("We use C++ and node.js")
    assert "node.js" in tokenize("We use C++ and node.js")


def test_tokenize_is_safe_when_searches_run_at_the_same_time():
    # Regression: a shared Snowball stemmer raised IndexError under concurrent searches.
    import threading

    text = "reconciliation processing transactions engineering reliability observability " * 40
    expected = tokenize(text)
    errors = []

    def work():
        try:
            for _ in range(100):
                assert tokenize(text) == expected
        except Exception as e:  # pragma: no cover - only on regression
            errors.append(repr(e))

    threads = [threading.Thread(target=work) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
