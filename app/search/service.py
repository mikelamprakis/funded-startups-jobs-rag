"""Search pipeline.

    parse -> SQL eligibility -> [expand] -> retrieve (BM25 and dense, in parallel, per variant)
          -> [RRF fusion] -> [cross-encoder rerank] -> group by vacancy -> cards + trace

Modes, each adding one stage to the one before:

    bm25             BM25 on the original relevance text
    dense            dense (pgvector cosine) on the original relevance text
    hybrid           BM25 + dense on the original, fused with RRF
    hybrid_expanded  BM25 + dense on the original and each expansion variant, fused with RRF
    full             hybrid_expanded, then the top fused passages reranked by the cross-encoder

Vacancy aggregation rule: walk the final passage order. A vacancy's rank is the rank of its
best passage. It shows that passage plus up to `max_excerpts_per_vacancy - 1` more of its
passages, taken in final order, but only from sections not already shown (so each excerpt
supports a different part of the advert). Each vacancy produces one card, so one long listing
cannot fill the result set.

If expansion or reranking fails, the search carries on without that stage and the trace
records the stage as "unavailable".
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Literal, get_args

from sqlalchemy import text

from app.config import get_settings
from app.db import engine
from app.retrieval.embeddings import get_embedder
from app.retrieval.rerank import get_reranker
from app.search.eligibility import VacancyRow, select_eligible
from app.search.expand import expand, original_only
from app.search.fusion import rrf
from app.search.parse import parse_query
from app.retrieval.snapshot import Snapshot, store

log = logging.getLogger(__name__)

Mode = Literal["bm25", "dense", "hybrid", "hybrid_expanded", "full"]
MODES: tuple[str, ...] = get_args(Mode)
_EXPANDED = {"hybrid_expanded", "full"}
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="retrieve")


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)


def bm25_list(snapshot: Snapshot, query: str, eligible_passage_ids: set[str], depth: int) -> list[dict]:
    # In-memory BM25 over eligible passages only; no database call.
    hits = snapshot.bm25.search(query, depth, eligible_passage_ids)
    return [{"rank": rank, "passage_id": hit.passage_id, "vacancy_id": snapshot.passage_vacancy[hit.passage_id],
             "score": round(hit.score, 6)} for rank, hit in enumerate(hits, start=1)]


def dense_lists(snapshot: Snapshot, queries: list[str], eligible_passage_ids: set[str], depth: int) -> list[list[dict]]:
    """Exact cosine scan in pgvector over the snapshot's eligible passages, one list per query."""
    # The only embedding done per request: each wording becomes a 384-number vector.
    if not eligible_passage_ids:
        return [[] for _ in queries]
    query_vectors = get_embedder().embed_queries(queries)
    ranked_lists = []
    # For each vector, Postgres (pgvector) compares it with every eligible passage's stored vector
    # (`<=>` is cosine distance, so 1 - distance = similarity) and returns the closest `depth`.
    with engine().connect() as conn:
        for query_vector in query_vectors:
            vector_literal = "[" + ",".join(f"{value:.7f}" for value in query_vector) + "]"
            rows = conn.execute(
                text(
                    """SELECT id, 1 - (embedding <=> CAST(:q AS vector)) AS score FROM passages
                       WHERE id = ANY(:ids)
                       ORDER BY embedding <=> CAST(:q AS vector), id LIMIT :k"""
                ),
                {"q": vector_literal, "ids": sorted(eligible_passage_ids), "k": depth},
            ).all()
            ranked_lists.append([{"rank": rank, "passage_id": row.id, "vacancy_id": snapshot.passage_vacancy[row.id],
                                  "score": round(float(row.score), 6)} for rank, row in enumerate(rows, start=1)])
    return ranked_lists


def dense_list(snapshot: Snapshot, query: str, eligible_passage_ids: set[str], depth: int) -> list[dict]:
    return dense_lists(snapshot, [query], eligible_passage_ids, depth)[0]


def _retrieve(snapshot: Snapshot, variants: list, retrievers: list[str], eligible_passage_ids: set[str],
              depth: int, timings: dict) -> dict[str, dict]:
    """Run BM25 and dense for every variant; dense runs on a worker thread alongside BM25."""
    # Dense is the slow one (embedding + a database query), so it gets the worker thread.
    variant_texts = [variant.text for variant in variants]

    def run_dense():
        started = time.perf_counter()
        result = dense_lists(snapshot, variant_texts, eligible_passage_ids, depth)
        timings["retrieve_dense"] = _elapsed_ms(started)
        return result

    retrieve_started = time.perf_counter()
    dense_future = _pool.submit(run_dense) if "dense" in retrievers else None
    bm25_results = None
    if "bm25" in retrievers:
        started = time.perf_counter()
        bm25_results = [bm25_list(snapshot, variant_text, eligible_passage_ids, depth) for variant_text in variant_texts]
        timings["retrieve_bm25"] = _elapsed_ms(started)
    dense_results = dense_future.result() if dense_future else None
    timings["retrieve"] = _elapsed_ms(retrieve_started)

    # Name every list "<retriever>:<wording>", e.g. "bm25:q0", "dense:q2", so the trace shows
    # which list found each passage.
    lists: dict[str, dict] = {}
    for retriever, results in (("bm25", bm25_results), ("dense", dense_results)):
        if results is None:
            continue
        for variant, candidates in zip(variants, results):
            lists[f"{retriever}:{variant.id}"] = {"retriever": retriever, "query_id": variant.id,
                                                  "query": variant.text, "candidates": candidates}
    return lists


def _timing_statement(vacancy, announced_on: date | None) -> str:
    # The wording on each card about when the job appeared relative to the round. "Published after"
    # needs a trustworthy provider date; otherwise we only say when our collector first saw it.
    if announced_on is None:
        return "No funding event to compare against."
    if vacancy.published_at_reliable and vacancy.published_at:
        published_on = vacancy.published_at.date()
        days = (published_on - announced_on).days
        return (f"Published after the round ({published_on}, {days} days after {announced_on})." if days >= 0
                else f"Published before the round ({published_on}, {-days} days before {announced_on}).")
    first_seen_on = vacancy.first_seen_at.date()
    before_or_after = "after" if first_seen_on >= announced_on else "before"
    return (f"No reliable publication date. First observed by our collector {before_or_after} "
            f"the round ({first_seen_on}).")


def _card(rank: int, eligible_vacancy: VacancyRow, excerpts: list[dict], as_of: date, stale_days: int) -> dict:
    # Only shapes data that was already fetched: job, quotes, funding citation, location, status.
    vacancy = eligible_vacancy.row
    unresolved = []
    if eligible_vacancy.location_status == "unresolved":
        unresolved.append({"constraint": "location", "reason": eligible_vacancy.location_reason})
    days_since_check = (as_of - vacancy.last_seen_at.date()).days
    return {
        "rank": rank,
        "vacancy_id": vacancy.id,
        "title": vacancy.title,
        "company": {"id": vacancy.company_id, "name": vacancy.company_name, "domain": vacancy.official_domain},
        "apply_url": vacancy.apply_url,
        "listing_url": vacancy.source_url,
        "excerpts": excerpts,
        "funding": {
            "event_id": vacancy.funding_id,
            "announced_on": vacancy.announced_on.isoformat(),
            "stage": vacancy.stage,
            "amount": vacancy.amount_text,
            "source_title": vacancy.source_title,
            "source_url": vacancy.funding_url,
            "corroborating": vacancy.corroborating,
            "provenance": vacancy.funding_provenance,
        },
        "location": {
            "stated": vacancy.location_text,
            "workplace_type": vacancy.workplace_type,
            "cities": list(vacancy.cities),
            "country": vacancy.country,
            "constraint_status": eligible_vacancy.location_status,
            "reason": eligible_vacancy.location_reason,
        },
        "status": {
            "board_status": vacancy.status,
            "last_successful_check": vacancy.last_seen_at.isoformat(),
            "days_since_check": days_since_check,
            "stale_check": days_since_check > stale_days,
            "first_seen": vacancy.first_seen_at.isoformat(),
            "published_at": vacancy.published_at.isoformat() if vacancy.published_at else None,
            "published_at_reliable": vacancy.published_at_reliable,
            "timing": _timing_statement(vacancy, vacancy.announced_on),
        },
        "unresolved_constraints": unresolved,
    }



def search(query: str, dataset: str | None = None, mode: Mode = "bm25", depth: int | None = None,
           limit: int | None = None, include_unresolved: bool = True) -> dict:
    """One search request, step by step.

    Used by POST /search, the replay page (once per mode) and the benchmark. Nothing here ingests
    or re-embeds documents; it reads the loaded models, the BM25 index and Postgres.

        0. snapshot  which passage set is active (cached in memory)
        1. parse     request -> strict filters + text to rank on
        2. filter    SQL picks the eligible jobs and records why the others were excluded
        3. expand    a few rewordings of the request         (hybrid_expanded, full)
        4. retrieve  BM25 and/or dense, per wording            (every mode)
        5. fuse      Reciprocal Rank Fusion of all the lists   (hybrid, hybrid_expanded, full)
        6. rerank    cross-encoder on the top passages         (full)
        7. present   group passages by job, build cards + the full trace
    Each step's time goes into `timings`, which the trace and the benchmark report.
    """
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}; expected one of {', '.join(MODES)}")
    settings = get_settings()
    dataset = dataset or settings.default_dataset
    depth = depth or settings.candidate_depth
    limit = limit or settings.max_results
    timings: dict[str, float] = {}
    search_started = time.perf_counter()

    # 0. The snapshot
    # The active passage set and its BM25 index. Normally reused from memory; rebuilt only if a seed
    # or live refresh has published a newer version since the last search (see snapshot.py).
    started = time.perf_counter()
    snapshot = store.get(dataset)
    timings["snapshot"] = _elapsed_ms(started)

    # 1. Parse
    # Pure Python, no database. "last 90 days", "remote or hybrid", "Leeds or Manchester" become
    # strict filters; the rest ("senior backend… transaction processing") is the text we rank on.
    started = time.perf_counter()
    parsed = parse_query(query)
    timings["parse"] = _elapsed_ms(started)

    # 2. Filter (SQL)
    # One SQL query decides which jobs are allowed at all: funding inside the window (on the
    # dataset's clock), board status open and recently checked, location matching. Every other
    # job goes into `eligibility.excluded` with its reasons. Then we keep only those jobs' passage IDs:
    # every later step searches inside this set, so an excluded job can never reach the results.
    started = time.perf_counter()
    eligibility = select_eligible(dataset, snapshot.as_of, parsed, settings.stale_after_days, include_unresolved)
    eligible_passage_ids = {passage_id for passage_id, vacancy_id in snapshot.passage_vacancy.items()
                            if vacancy_id in eligibility.eligible}
    timings["filter_sql"] = _elapsed_ms(started)

    # 3. Expand (modes hybrid_expanded and full)
    # Up to 3 rewordings of the ranking text from fixed rules, plus the original as "q0". In other
    # modes only q0 is used. If expansion fails, the search carries on with the original alone.
    started = time.perf_counter()
    if mode in _EXPANDED:
        try:
            expansion = expand(parsed.relevance_text, settings.expansion_max_variants)
        except Exception as e:  # never let an optional stage break search
            log.exception("query expansion failed")
            expansion = original_only(parsed.relevance_text, "unavailable", f"{type(e).__name__}: {e}")
    else:
        expansion = original_only(parsed.relevance_text, "not_used")
    timings["expand"] = _elapsed_ms(started)

    # 4. Retrieve
    # bm25 / dense modes use one retriever; the others use both. Each (retriever, wording) pair
    # produces one ranked list of passages, e.g. 4 wordings x 2 retrievers = 8 lists in full mode.
    retrievers = [mode] if mode in ("bm25", "dense") else ["bm25", "dense"]
    lists = _retrieve(snapshot, expansion.variants, retrievers, eligible_passage_ids, depth, timings)

    # 5. Fuse
    # Single-retriever modes just take their one list. Otherwise RRF merges all the lists into one:
    # each passage scores the sum of 1 / (60 + rank) over the lists that found it (ranks, not scores).
    fusion = None
    if mode in ("bm25", "dense"):
        final = [dict(candidate, stage=mode) for candidate in lists[f"{mode}:q0"]["candidates"]]
    else:
        started = time.perf_counter()
        fused = rrf({name: ranked_list["candidates"] for name, ranked_list in lists.items()}, settings.rrf_k)
        timings["fuse"] = _elapsed_ms(started)
        fusion = {"method": "reciprocal rank fusion", "k": settings.rrf_k, "lists": list(lists),
                  "candidates": fused}
        final = [{"rank": item["rank"], "passage_id": item["passage_id"], "vacancy_id": item["vacancy_id"],
                  "score": item["score"], "stage": "rrf"} for item in fused]

    # 6. Rerank (full mode only)
    # The cross-encoder (loaded at startup) reads the ORIGINAL request together with each of the top
    # `rerank_depth` (30) fused passages and gives each one score; we re-sort by that score. This is
    # the most expensive step. If it fails, the fused order is kept and the trace says so.
    rerank = None
    if mode == "full":
        started = time.perf_counter()
        to_rerank, not_reranked = final[: settings.rerank_depth], final[settings.rerank_depth:]
        rerank = {"model": settings.rerank_model_id, "revision": settings.rerank_model_revision, "query": parsed.original,
                  "input": "passage indexed text (title + section heading + passage)",
                  "depth": settings.rerank_depth, "scored": len(to_rerank), "not_scored": len(not_reranked)}
        try:
            scores = get_reranker().score(parsed.original, [snapshot.indexed_text[candidate["passage_id"]] for candidate in to_rerank])
            ordered = sorted(zip(to_rerank, scores), key=lambda pair: (-pair[1], pair[0]["rank"]))
            reranked = [{"rank": new_rank, "passage_id": candidate["passage_id"], "vacancy_id": candidate["vacancy_id"],
                         "score": round(score, 6), "fused_rank": candidate["rank"],
                         "change": candidate["rank"] - new_rank}
                        for new_rank, (candidate, score) in enumerate(ordered, start=1)]
            rerank.update(status="ok", candidates=reranked)
            # Passages beyond the rerank depth keep their fused order, after the reranked ones.
            final = [dict(candidate, stage="rerank") for candidate in reranked] + [
                dict(candidate, rank=len(reranked) + offset, fused_rank=candidate["rank"])
                for offset, candidate in enumerate(not_reranked, start=1)]
        except Exception as e:
            log.exception("reranking failed")
            rerank.update(status="unavailable", error=f"{type(e).__name__}: {e}", candidates=[])
        timings["rerank"] = _elapsed_ms(started)

    # 7. Present
    # Fetch the original (quotable) text of every passage that appeared in any list, in one query.
    started = time.perf_counter()
    passage_ids = sorted({candidate["passage_id"] for ranked_list in lists.values()
                          for candidate in ranked_list["candidates"]})
    with engine().connect() as conn:
        passages_by_id = {
            row.id: row
            for row in conn.execute(
                text(
                    """SELECT p.id, p.revision_id, p.section_heading, p.section_index, p.char_start,
                              p.char_end, p.original_text, v.title
                       FROM passages p JOIN vacancies v ON v.id = p.vacancy_id
                       WHERE p.id = ANY(:ids)"""
                ),
                {"ids": passage_ids},
            )
        }
    found_by = {item["passage_id"]: [f"{contribution['list']} #{contribution['rank']}"
                                 for contribution in item["contributions"]]
                for item in (fusion["candidates"] if fusion else [])}

    # Group passages into jobs. Walk the final passage order: the first time a job appears fixes its
    # rank (a job ranks by its best passage). Keep up to 2 excerpts per job, each from a different
    # section, and stop adding new jobs at `limit` (10).
    order: list[str] = []
    picked: dict[str, list[dict]] = {}
    for candidate in final:
        vacancy_id = candidate["vacancy_id"]
        if vacancy_id not in picked:
            if len(order) == limit:
                continue
            order.append(vacancy_id)
            picked[vacancy_id] = []
        chosen = picked[vacancy_id]
        sections_shown = {passages_by_id[excerpt["passage_id"]].section_index for excerpt in chosen}
        section = passages_by_id[candidate["passage_id"]].section_index
        if len(chosen) < settings.max_excerpts_per_vacancy and section not in sections_shown:
            chosen.append(candidate)

    # Build one card per job, with its excerpts and the evidence for each.
    results = []
    for rank, vacancy_id in enumerate(order, start=1):
        excerpts = []
        for candidate in picked[vacancy_id]:
            passage = passages_by_id[candidate["passage_id"]]
            excerpt = {
                "passage_id": passage.id,
                "revision_id": passage.revision_id,
                "section_heading": passage.section_heading,
                "position": {"section_index": passage.section_index, "char_start": passage.char_start,
                             "char_end": passage.char_end},
                "text": passage.original_text,
                "rank": candidate["rank"],
                "score": candidate["score"],
                "stage": candidate["stage"],
            }
            if "fused_rank" in candidate:
                excerpt["fused_rank"] = candidate["fused_rank"]
            if found_by:
                excerpt["found_by"] = found_by[passage.id]
            excerpts.append(excerpt)
        results.append(_card(rank, eligibility.eligible[vacancy_id], excerpts, snapshot.as_of,
                             settings.stale_after_days))
    timings["group_and_cards"] = _elapsed_ms(started)
    timings["total"] = _elapsed_ms(search_started)

    # The response: the cards, plus a trace of every intermediate result (filters, exclusions,
    # wordings, every list with ranks and scores, fusion, reranking, timings). The search page's
    # "Trace" panel and the replay page are built from this.
    return {
        "query": query,
        "dataset": dataset,
        "as_of": snapshot.as_of.isoformat(),
        "clock": "fixed demo snapshot date" if snapshot.fixed_as_of else "current time",
        "mode": mode,
        "snapshot": snapshot.meta,
        "results": results,
        "notice": "Funding timing alone does not show that the round caused a vacancy.",
        "trace": {
            "parsed": parsed.to_dict(),
            "filters": eligibility.filters,
            "excluded": eligibility.excluded,
            "expansion": expansion.to_dict(),
            "eligible_passages": len(eligible_passage_ids),
            "depth": depth,
            "lists": lists,
            "fusion": fusion,
            "rerank": rerank,
            "final": [{key: candidate[key] for key in ("rank", "passage_id", "vacancy_id", "score", "stage")}
                      for candidate in final],
            "passages": {passage_id: {"vacancy_id": snapshot.passage_vacancy[passage_id], "vacancy_title": row.title,
                                      "section_heading": row.section_heading, "text": row.original_text}
                         for passage_id, row in passages_by_id.items()},
            "aggregation": "vacancy rank = rank of its best passage in the final order; up to "
                           f"{settings.max_excerpts_per_vacancy} excerpts per vacancy, each from a different section",
            "timings_ms": timings,
        },
    }
