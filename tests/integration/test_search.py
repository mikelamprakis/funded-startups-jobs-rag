"""End-to-end checks against the seeded demo database (needs Postgres + the cached model).

Run: docker compose up -d db && uv run alembic upgrade head && uv run pytest -m integration
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api import app
from app.db import engine, session
from app.ingest.seed import load_fixture, seed
from app.search import service
from app.search.service import MODES

pytestmark = pytest.mark.integration

EXAMPLE = (
    "Find senior backend roles at startups that announced funding in the last 90 days. I want "
    "transaction processing, event-driven systems, or reliability work. UK remote or hybrid in "
    "Leeds or Manchester."
)
EXPECTED = "vac_ledgerloop_ledger_platform"
MUST_EXCLUDE = {
    "vac_quillpay_platform": "stale",
    "vac_northstack_txn": "outside the 90-day window",
    "vac_kiln_event_pipeline": "closed",
    "vac_tallyhive_payments_london": "location mismatch",
}


@pytest.fixture(scope="module")
def client():
    try:
        with engine().connect() as conn:
            conn.execute(text("SELECT 1 FROM datasets LIMIT 1"))
    except Exception as e:  # pragma: no cover
        pytest.skip(f"database not available: {e}")
    with session() as db:
        seed(db, load_fixture())
    return TestClient(app)


def test_seed_is_idempotent(client):
    with session() as db:
        before = db.execute(text("SELECT corpus_version FROM datasets WHERE id='demo'")).scalar_one()
        summary = seed(db, load_fixture())
    assert summary["vacancies_reindexed"] == [] and summary["passages_embedded"] == 0
    assert summary["corpus_version"] == before
    with engine().connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM snapshots WHERE dataset_id='demo' AND is_active")).scalar() == 1


@pytest.mark.parametrize("mode", MODES)
def test_expected_role_returned_with_source_passage_and_exclusions_hold(client, mode):
    response = client.post("/search", json={"query": EXAMPLE, "mode": mode})
    assert response.status_code == 200
    body = response.json()
    assert body["as_of"] == "2026-11-30" and body["clock"] == "fixed demo snapshot date"
    ids = [card["vacancy_id"] for card in body["results"]]
    assert EXPECTED in ids

    card = body["results"][ids.index(EXPECTED)]
    quoted = " ".join(excerpt["text"] for excerpt in card["excerpts"])
    assert "Reconcile transactions arriving from our Kafka event stream" in quoted
    assert card["apply_url"].startswith("https://jobs.ashbyhq.example/ledgerloop/")
    assert card["funding"]["source_url"] == "https://northern-ventures.example/news/ledgerloop-series-a"
    assert card["funding"]["announced_on"] == "2026-10-14"
    assert card["location"]["constraint_status"] == "match"
    assert card["status"]["timing"].startswith("Published after the round")

    excluded = {job["vacancy_id"]: " ".join(job["reasons"]) for job in body["trace"]["excluded"]}
    for vacancy_id, reason in MUST_EXCLUDE.items():
        assert vacancy_id not in ids
        assert reason in excluded[vacancy_id]


def test_unknown_location_is_never_a_confirmed_match(client):
    body = client.post("/search", json={"query": EXAMPLE, "mode": "dense"}).json()
    card = next(card for card in body["results"] if card["vacancy_id"] == "vac_mossbank_settlement")
    assert card["location"]["constraint_status"] == "unresolved"
    assert card["unresolved_constraints"][0]["constraint"] == "location"
    strict = client.post("/search", json={"query": EXAMPLE, "include_unresolved": False}).json()
    assert "vac_mossbank_settlement" not in [card["vacancy_id"] for card in strict["results"]]


def test_missing_publication_date_uses_first_observed_wording(client):
    body = client.post("/search", json={"query": EXAMPLE, "mode": "dense"}).json()
    card = next(card for card in body["results"] if card["vacancy_id"] == "vac_tallyhive_backend_remote")
    assert card["status"]["timing"].startswith("No reliable publication date. First observed")


@pytest.mark.parametrize("mode", MODES)
def test_trace_ranks_and_scores_agree_with_results(client, mode):
    body = client.post("/search", json={"query": EXAMPLE, "mode": mode}).json()
    trace = body["trace"]

    # Every list is ranked 1..n by descending score.
    for ranked_list in trace["lists"].values():
        ranks = [candidate["rank"] for candidate in ranked_list["candidates"]]
        scores = [candidate["score"] for candidate in ranked_list["candidates"]]
        assert ranks == list(range(1, len(ranks) + 1)) and scores == sorted(scores, reverse=True)

    # Fusion scores can be recomputed from the list ranks.
    if trace["fusion"]:
        rrf_k = trace["fusion"]["k"]
        expected = {}
        for ranked_list in trace["lists"].values():
            for candidate in ranked_list["candidates"]:
                passage_id = candidate["passage_id"]
                expected[passage_id] = expected.get(passage_id, 0) + 1 / (rrf_k + candidate["rank"])
        fused = trace["fusion"]["candidates"]
        assert ({item["passage_id"]: item["score"] for item in fused}
                == {passage_id: round(score, 6) for passage_id, score in expected.items()})
        assert [item["score"] for item in fused] == sorted((item["score"] for item in fused), reverse=True)

    # Reranked passages are ordered by the cross-encoder score and remember their fused rank.
    if mode == "full":
        rerank = trace["rerank"]
        assert rerank["status"] == "ok" and rerank["query"] == EXAMPLE
        rerank_scores = [candidate["score"] for candidate in rerank["candidates"]]
        assert rerank_scores == sorted(rerank_scores, reverse=True)
        fused_rank = {item["passage_id"]: item["rank"] for item in trace["fusion"]["candidates"]}
        for candidate in rerank["candidates"]:
            assert candidate["fused_rank"] == fused_rank[candidate["passage_id"]]

    # Cards use exactly the final ranks and scores, in order of each vacancy's best passage.
    final = {candidate["passage_id"]: candidate for candidate in trace["final"]}
    best = []
    for card in body["results"]:
        sections = [excerpt["position"]["section_index"] for excerpt in card["excerpts"]]
        assert len(sections) == len(set(sections))  # each excerpt from a different section
        for excerpt in card["excerpts"]:
            in_final = final[excerpt["passage_id"]]
            assert ((in_final["rank"], in_final["score"], in_final["stage"], in_final["vacancy_id"])
                    == (excerpt["rank"], excerpt["score"], excerpt["stage"], card["vacancy_id"]))
            assert excerpt["passage_id"] in trace["passages"]
        best.append(card["excerpts"][0]["rank"])
    assert best == sorted(best)


def test_expansion_variants_are_recorded_and_keep_the_original(client):
    trace = client.post("/search", json={"query": EXAMPLE, "mode": "hybrid_expanded"}).json()["trace"]
    expansion = trace["expansion"]
    assert expansion["implementation"] == "rules-v1" and expansion["status"] == "ok"
    assert expansion["variants"][0] == {"id": "q0", "text": trace["parsed"]["relevance_text"],
                                        "source": "original", "replaced": None}
    assert 1 < len(expansion["variants"]) <= expansion["max_variants"] + 1
    assert set(trace["lists"]) == {f"{retriever}:{variant['id']}"
                                   for retriever in ("bm25", "dense") for variant in expansion["variants"]}


def test_search_still_answers_when_expansion_fails(client, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("expansion offline")
    monkeypatch.setattr(service, "expand", boom)
    body = client.post("/search", json={"query": EXAMPLE, "mode": "full"}).json()
    assert body["trace"]["expansion"]["status"] == "unavailable"
    assert [variant["id"] for variant in body["trace"]["expansion"]["variants"]] == ["q0"]
    assert EXPECTED in [card["vacancy_id"] for card in body["results"]]
    assert all(card["excerpts"] for card in body["results"])


def test_search_still_answers_when_reranker_fails(client, monkeypatch):
    def boom():
        raise RuntimeError("model missing")
    monkeypatch.setattr(service, "get_reranker", boom)
    body = client.post("/search", json={"query": EXAMPLE, "mode": "full"}).json()
    assert body["trace"]["rerank"]["status"] == "unavailable"
    assert {excerpt["stage"] for card in body["results"] for excerpt in card["excerpts"]} == {"rrf"}
    assert EXPECTED in [card["vacancy_id"] for card in body["results"]]


def test_replay_matches_each_mode_and_scores_the_labelled_query(client):
    body = client.post("/replay", json={"query_id": "q-example-brief"}).json()
    assert body["label"]["id"] == "q-example-brief" and body["label"]["labelled_after_results"] is True
    assert [stage["mode"] for stage in body["stages"]] == list(MODES)
    for stage in body["stages"]:
        single = client.post("/search", json={"query": EXAMPLE, "mode": stage["mode"]}).json()
        assert stage["ranking"] == [card["vacancy_id"] for card in single["results"]]
        assert stage["metrics"]["leaked"] == [] and stage["metrics"]["all_evidence_found"] is True
        assert stage["metrics"]["recall@10"] == 1.0
    ndcg = {stage["mode"]: stage["metrics"]["ndcg@5"] for stage in body["stages"]}
    assert 0 <= min(ndcg.values()) and max(ndcg.values()) <= 1
    # Every returned job has one explained step per stage, and ranks agree with the stage rankings.
    for vacancy_id, steps in body["journeys"].items():
        assert [step["mode"] for step in steps] == list(MODES)
        for step, stage in zip(steps, body["stages"]):
            expected = stage["ranking"].index(vacancy_id) + 1 if vacancy_id in stage["ranking"] else None
            assert step["rank"] == expected and step["explanation"]
    full_step = body["journeys"][EXPECTED][-1]["explanation"]
    assert full_step.startswith("The cross-encoder scored its best passage")


def test_replay_of_an_unlabelled_query_has_no_scores(client):
    body = client.post("/replay", json={"query": "Staff engineer settlement systems"}).json()
    assert body["label"] is None
    assert all("metrics" not in stage for stage in body["stages"])
    assert body["vacancies"] and all(vacancy["grade"] is None for vacancy in body["vacancies"])


def test_labelled_queries_are_listed(client):
    ids = [labelled["id"] for labelled in client.get("/eval/queries").json()]
    assert "q-example-brief" in ids
