"""Replay: run one request through every configuration and explain what each stage did.

The five modes form a ladder, each adding one stage:

    bm25, dense  ->  hybrid (RRF of the two)  ->  hybrid_expanded (+ query variants)  ->  full (+ rerank)

For every vacancy in any result list, `journeys` gives its rank at each stage and one sentence,
generated from that run's trace, saying why it landed there. The sentences quote real ranks and
scores, so they stay correct for any query. If the request matches a labelled query
(data/demo/queries.json), each stage also gets metrics (app/evaluation/metrics.py).

Modes run one after another, so each stage's time is its own and not contention between them.
"""

from __future__ import annotations

from app.evaluation.metrics import evaluate, find_query
from app.search.service import search

STAGES = [
    {"mode": "bm25", "label": "BM25", "compare_to": [],
     "adds": "Ranks passages by the words they share with the request (Okapi BM25)."},
    {"mode": "dense", "label": "Dense", "compare_to": [],
     "adds": "Ranks passages by meaning: how close their embedding is to the request's."},
    {"mode": "hybrid", "label": "Hybrid (RRF)", "compare_to": ["bm25", "dense"],
     "adds": "Combines the BM25 and dense lists with Reciprocal Rank Fusion: passages both rank well win."},
    {"mode": "hybrid_expanded", "label": "Hybrid + expansion", "compare_to": ["hybrid"],
     "adds": "Also searches reworded versions of the request, then fuses all the lists."},
    {"mode": "full", "label": "Full (reranked)", "compare_to": ["hybrid_expanded"],
     "adds": "A cross-encoder rereads the request with each shortlisted passage and reorders them."},
]
GRADE_NAME = {3: "highly relevant", 2: "relevant", 1: "partly relevant", 0: "not relevant"}


def _rank_of(run: dict) -> dict[str, int]:
    return {card["vacancy_id"]: card["rank"] for card in run["results"]}


def _list_rank(trace: dict, list_name: str, passage_id: str) -> int | None:
    ranked_list = trace["lists"].get(list_name)
    if not ranked_list:
        return None
    return next((candidate["rank"] for candidate in ranked_list["candidates"]
                 if candidate["passage_id"] == passage_id), None)


def _explain(mode: str, run: dict, card: dict) -> str:
    trace = run["trace"]
    best_excerpt = card["excerpts"][0]
    passage_id = best_excerpt["passage_id"]
    if mode == "bm25":
        return (f"BM25 ranked its best passage #{best_excerpt['rank']} (score {best_excerpt['score']:.2f}) "
                f"by counting shared words.")
    if mode == "dense":
        return (f"Dense ranked its best passage #{best_excerpt['rank']} (similarity {best_excerpt['score']:.3f}) "
                f"by meaning.")
    fused = next(item for item in trace["fusion"]["candidates"] if item["passage_id"] == passage_id)
    rrf_k = trace["fusion"]["k"]
    if mode == "hybrid":
        names = {"bm25": "BM25", "dense": "dense"}
        parts = " + ".join(f"1/({rrf_k}+{contribution['rank']}) from {names[contribution['list'].split(':')[0]]}"
                           for contribution in fused["contributions"])
        missing = [retriever for retriever in ("bm25", "dense")
                   if not any(contribution["list"].startswith(retriever) for contribution in fused["contributions"])]
        note = f" It was missing from {' and '.join(missing)}." if missing else ""
        return f"RRF: {parts} = {fused['score']:.5f}, fused #{fused['rank']}.{note}"
    if mode == "hybrid_expanded":
        variants = {variant["id"]: variant for variant in trace["expansion"]["variants"]}
        better = []
        for contribution in fused["contributions"]:
            retriever, wording_id = contribution["list"].split(":")
            if wording_id == "q0":
                continue
            original_rank = _list_rank(trace, f"{retriever}:q0", passage_id)
            if original_rank is None or contribution["rank"] < original_rank:
                gain = original_rank - contribution["rank"] if original_rank else 99
                better.append((gain, contribution, original_rank, variants[wording_id]))
        list_count = len(fused["contributions"])
        if not better:
            return (f"No reworded request ranked its best passage above the original wording. Its score from "
                    f"{list_count} lists is {fused['score']:.5f}, fused #{fused['rank']}.")
        better.sort(key=lambda entry: -entry[0])
        _, contribution, original_rank, variant = better[0]
        name = {"bm25": "BM25", "dense": "dense"}[contribution["list"].split(":")[0]]
        was = f"#{original_rank}" if original_rank else "not found"
        others = len(better) - 1
        more = (f" {others} other reworded list{'s' if others > 1 else ''} also ranked it higher."
                if others else "")
        return (f"Reworded request {variant['id']} (rewrote “{variant['replaced']}”) ranked its best passage "
                f"#{contribution['rank']} in {name} (original wording: {was}).{more} Fused score {fused['score']:.5f} "
                f"from {list_count} lists, fused #{fused['rank']}.")
    # full
    rerank = trace["rerank"]
    if rerank["status"] != "ok":
        return "The reranker was unavailable, so this stage kept the fused order."
    entry = next((candidate for candidate in rerank["candidates"] if candidate["passage_id"] == passage_id), None)
    if entry is None:
        return f"Its best passage was below the rerank cap of {rerank['depth']}, so it kept its fused order."
    move = ("did not move" if entry["change"] == 0 else
            f"moved up {entry['change']}" if entry["change"] > 0 else f"moved down {-entry['change']}")
    return (f"The cross-encoder scored its best passage {entry['score']:.2f}: fused #{entry['fused_rank']} "
            f"→ #{entry['rank']} ({move}).")


def _summary(stage: dict, ranks: dict[str, dict[str, int]], titles: dict[str, str],
             labels: dict[str, int] | None) -> str:
    mode = stage["mode"]
    this_stage = ranks[mode]
    if not this_stage:
        return "No eligible job matched."
    top = min(this_stage, key=this_stage.get)
    grade = f" ({GRADE_NAME[labels.get(top, 0)]})" if labels is not None else ""
    sentences = [f"Top result: {titles[top]}{grade}."]
    if len(stage["compare_to"]) == 1:
        previous = ranks[stage["compare_to"][0]]
        moves = [(previous[vacancy_id] - this_stage[vacancy_id], vacancy_id) for vacancy_id in this_stage
                 if vacancy_id in previous and previous[vacancy_id] != this_stage[vacancy_id]]
        if not moves:
            sentences.append("No job changed rank.")
        else:
            rise, risen = max(moves)
            fall, fallen = min(moves)
            if rise > 0:
                sentences.append(f"Biggest rise: {titles[risen]} ({previous[risen]} → {this_stage[risen]}).")
            if fall < 0:
                sentences.append(f"Biggest fall: {titles[fallen]} ({previous[fallen]} → {this_stage[fallen]}).")
    return " ".join(sentences)


def replay(query: str, include_unresolved: bool = True, query_id: str | None = None) -> dict:
    label = find_query(text=query, query_id=query_id)
    if label and query_id:
        query = label["query"]
    runs = {stage["mode"]: search(query, mode=stage["mode"], include_unresolved=include_unresolved)
            for stage in STAGES}
    ranks = {mode: _rank_of(run) for mode, run in runs.items()}
    cards = {mode: {card["vacancy_id"]: card for card in run["results"]} for mode, run in runs.items()}
    titles: dict[str, str] = {}
    companies: dict[str, str] = {}
    for run in runs.values():
        for card in run["results"]:
            titles[card["vacancy_id"]] = card["title"]
            companies[card["vacancy_id"]] = card["company"]["name"]
    labels = label["labels"] if label else None

    stages = []
    for stage in STAGES:
        run = runs[stage["mode"]]
        stage_result = {**stage, "total_ms": run["trace"]["timings_ms"]["total"],
                        "timings_ms": run["trace"]["timings_ms"],
                        "ranking": [card["vacancy_id"] for card in run["results"]],
                        "summary": _summary(stage, ranks, titles, labels)}
        if label:
            stage_result["metrics"] = evaluate(run["results"], label)
        stages.append(stage_result)

    journeys = {}
    for vacancy_id in titles:
        steps = []
        for stage in STAGES:
            mode = stage["mode"]
            card = cards[mode].get(vacancy_id)
            previous = [ranks[earlier].get(vacancy_id) for earlier in stage["compare_to"]]
            steps.append({
                "mode": mode,
                "rank": card["rank"] if card else None,
                "previous": previous,
                "passage_id": card["excerpts"][0]["passage_id"] if card else None,
                "explanation": _explain(mode, runs[mode], card) if card else "Not in this stage's results.",
            })
        journeys[vacancy_id] = steps

    order = sorted(titles, key=lambda vacancy_id: (ranks["full"].get(vacancy_id, 99),
                                                   ranks["hybrid_expanded"].get(vacancy_id, 99)))
    full_run = runs["full"]
    return {
        "query": query,
        "as_of": full_run["as_of"],
        "clock": full_run["clock"],
        "dataset": full_run["dataset"],
        "label": None if not label else {key: label[key] for key in
                                         ("id", "split", "labelled_after_results", "categories", "labels", "reasons",
                                          "must_exclude", "exclusion_reasons", "expect_empty")},
        "stages": stages,
        "vacancies": [{"vacancy_id": vacancy_id, "title": titles[vacancy_id], "company": companies[vacancy_id],
                       "grade": labels.get(vacancy_id, 0) if labels is not None else None} for vacancy_id in order],
        "journeys": journeys,
        "runs": runs,
    }
