"""The benchmark harness and the keyword baseline (needs the seeded demo database)."""

import pytest
from sqlalchemy import text

import app.evaluation.benchmark as benchmark_module
from app.evaluation.benchmark import _percentile, benchmark, keyword_baseline, to_markdown
from app.db import engine
from app.evaluation.metrics import load_queries

pytestmark = pytest.mark.integration


# Skip every test here when the demo database isn't running, like the other integration tests.
@pytest.fixture(autouse=True, scope="module")
def database():
    try:
        with engine().connect() as conn:
            conn.execute(text("SELECT 1 FROM datasets WHERE id = 'demo'"))
    except Exception as e:  # pragma: no cover
        pytest.skip(f"database not available: {e}")


# The simple title + keyword baseline must respect the same filters as the real search: it never
# returns an excluded job, and returns nothing for "no match" queries. Otherwise the comparison
# with the other modes would be unfair.
def test_keyword_baseline_obeys_the_same_filters():
    for labelled in load_queries():
        ids = [card["vacancy_id"] for card in keyword_baseline(labelled["query"])["results"]]
        assert not set(ids) & set(labelled["must_exclude"]), labelled["id"]
        if labelled["expect_empty"]:
            assert ids == []


# Same query twice, same results. The benchmark relies on runs being repeatable.
def test_keyword_baseline_is_deterministic():
    query = load_queries()[0]["query"]
    assert keyword_baseline(query)["results"] == keyword_baseline(query)["results"]


# Runs the benchmark on just 3 queries and 2 modes, then checks the summary adds up: query
# counts, how many were scored, timed runs, the empty-result check, and the markdown table.
def test_benchmark_summary_shape(monkeypatch):
    few = tuple(labelled for labelled in load_queries()
                if labelled["id"] in {"q-dbt-airflow", "q-cardiff-last-week", "q-ios-swiftui"})
    monkeypatch.setattr(benchmark_module, "load_queries", lambda: few)
    run = benchmark("test", repeats=1, modes=("keyword", "bm25"))
    assert run["queries"] == 3 and run["structured_facts"] == {"filters_ok": 3, "of": 3}
    bm25 = run["summary"]["bm25"]
    assert bm25["queries_scored"] == 2 and bm25["latency_ms"]["runs"] == 3 and bm25["empty_ok"] == "1/1"
    assert "| BM25 only |" in to_markdown(run)


# p50 / p95 latency use the nearest-rank percentile: for 1..20, p50 is 10 and p95 is 19.
def test_nearest_rank_percentile():
    values = list(range(1, 21))  # 1..20
    assert _percentile(values, 50) == 10 and _percentile(values, 95) == 19 and _percentile([7.0], 95) == 7.0
