"""Offline benchmark over the frozen demo snapshot and the labelled queries.

    python -m app.cli benchmark                 # test split, all modes, 3 timed repeats
    python -m app.cli benchmark --split dev --repeats 1

What is held fixed across modes: corpus (demo snapshot), as-of date, eligibility filters,
model revisions, expansion implementation (deterministic rules-v1), candidate depth, rerank
depth and ranking cutoffs. Only the retrieval configuration changes.

Modes compared:
  keyword          title-and-keyword baseline (below): no term weighting, no embeddings
  bm25, dense, hybrid, hybrid_expanded, full   the app's own modes (app/search/service.py)

Keyword baseline: same tokenizer (lower-case, stop words removed, Snowball stems) and the same
eligible vacancies; score = 3 x distinct request terms found in the job title + 1 x distinct
request terms found anywhere in the description. Ties break by vacancy id. Its excerpt is the
passage with the most request terms.

Quality: every labelled query is scored with app/evaluation/metrics.py. Recall@10 and nDCG@10 are
averaged over queries that have at least one relevant vacancy (grade >= 2); queries with none
are reported through leaks and empty-result checks instead. Structured facts (the parsed
filters, required exclusions) are checked separately from ranking.

Latency: each (query, mode) runs once to warm up and is then timed `repeats` times in-process
(no HTTP). We report p50 and p95 of end-to-end time and of each stage over all timed runs.
"""

from __future__ import annotations

import json
import math
import os
import platform
import statistics
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from app.retrieval.bm25 import tokenize
from app.config import get_settings
from app.evaluation.metrics import RELEVANT_GRADE, evaluate, load_queries
from app.search.eligibility import select_eligible
from app.search.parse import parse_query
from app.search.service import MODES, search
from app.retrieval.snapshot import store

ALL_MODES = ("keyword", *MODES)
RESULTS_DIR = Path(__file__).resolve().parents[2] / "benchmarks" / "results"
# The committed quality floor that tests/quality_gate/test_quality_gate.py compares every run against.
BASELINE_FILE = Path(__file__).resolve().parents[2] / "benchmarks" / "baseline.json"
GATED_METRICS = ("recall@10", "ndcg@10", "mrr")
LABEL = {"keyword": "Title + keyword baseline", "bm25": "BM25 only", "dense": "Dense only",
         "hybrid": "Hybrid (RRF)", "hybrid_expanded": "Hybrid + expansion", "full": "Full (reranked)"}


def keyword_baseline(query: str, dataset: str = "demo", include_unresolved: bool = True) -> dict:
    settings = get_settings()
    started = time.perf_counter()
    snapshot = store.get(dataset)
    parsed = parse_query(query)
    eligibility = select_eligible(dataset, snapshot.as_of, parsed, settings.stale_after_days, include_unresolved)
    terms = set(tokenize(parsed.relevance_text))
    passages_by_vacancy: dict[str, list[str]] = {}
    for passage_id, vacancy_id in snapshot.passage_vacancy.items():
        if vacancy_id in eligibility.eligible:
            passages_by_vacancy.setdefault(vacancy_id, []).append(passage_id)
    scored = []
    for vacancy_id, eligible_vacancy in eligibility.eligible.items():
        title_terms = set(tokenize(eligible_vacancy.row.title))
        passage_ids = passages_by_vacancy.get(vacancy_id, [])
        matched_terms = {passage_id: terms & set(tokenize(snapshot.indexed_text[passage_id]))
                         for passage_id in passage_ids}
        body_terms = set().union(*matched_terms.values()) if matched_terms else set()
        score = 3 * len(terms & title_terms) + len(terms & body_terms)
        if score == 0:
            continue
        best_passage = (max(passage_ids, key=lambda passage_id: (len(matched_terms[passage_id]), passage_id))
                        if passage_ids else None)
        scored.append((score, vacancy_id, best_passage))
    scored.sort(key=lambda entry: (-entry[0], entry[1]))
    results = [{"rank": rank, "vacancy_id": vacancy_id, "score": score,
                "excerpts": [{"passage_id": best_passage, "text": snapshot.indexed_text[best_passage]}]
                if best_passage else []}
               for rank, (score, vacancy_id, best_passage) in enumerate(scored[: settings.max_results], start=1)]
    total_ms = round((time.perf_counter() - started) * 1000, 2)
    return {"results": results, "trace": {"parsed": parsed.to_dict(), "timings_ms": {"total": total_ms}}}


def run_mode(mode: str, query: str) -> dict:
    return keyword_baseline(query) if mode == "keyword" else search(query, dataset="demo", mode=mode)


def _percentile(values: list[float], percent: float) -> float:
    values = sorted(values)
    index = max(0, min(len(values) - 1, math.ceil(percent / 100 * len(values)) - 1))  # nearest-rank percentile
    return round(values[index], 1)


def _hardware() -> dict:
    hardware = {"platform": platform.platform(), "machine": platform.machine(),
                "python": platform.python_version(), "cpu_count": os.cpu_count()}
    try:
        hardware["cpu"] = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True,
                                         text=True, timeout=5).stdout.strip() or platform.processor()
        hardware["ram_gb"] = round(int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True,
                                                      text=True, timeout=5).stdout) / 2**30, 1)
    except Exception:
        hardware["cpu"] = platform.processor()
    hardware["in_container"] = Path("/.dockerenv").exists()
    return hardware


def _structured_facts(labelled: dict) -> dict:
    parsed = parse_query(labelled["query"])
    location = parsed.location
    got = {"funding_within_days": parsed.funding_within_days,
           "workplace_types": sorted(location.workplace_types) if location else [],
           "cities": sorted(location.cities) if location else [],
           "uk_only": location.uk_only if location else False}
    expected = labelled["expected_filters"]
    want = {**expected, "workplace_types": sorted(expected["workplace_types"]), "cities": sorted(expected["cities"])}
    return {"filters_ok": got == want, "got": got, "want": want}


def benchmark(split: str = "test", repeats: int = 3, modes: tuple[str, ...] = ALL_MODES,
              progress=lambda *_: None) -> dict:
    queries = [labelled for labelled in load_queries() if labelled["split"] == split]
    snapshot = store.get("demo")
    started = datetime.now(timezone.utc)
    per_query: list[dict] = []
    timings: dict[str, list[dict]] = {mode: [] for mode in modes}
    for number, labelled in enumerate(queries, 1):
        progress(f"[{number}/{len(queries)}] {labelled['id']}")
        row = {"id": labelled["id"], "categories": labelled["categories"],
               "has_relevant": any(grade >= RELEVANT_GRADE for grade in labelled["labels"].values()),
               "facts": _structured_facts(labelled), "modes": {}}
        for mode in modes:
            response = run_mode(mode, labelled["query"])  # warm-up run, also the run we score (deterministic)
            for _ in range(repeats):
                timings[mode].append(run_mode(mode, labelled["query"])["trace"]["timings_ms"])
            scores = evaluate(response["results"], labelled, ks=(3, 5, 10))
            row["modes"][mode] = {
                "ranking": [card["vacancy_id"] for card in response["results"]],
                **{key: scores[key] for key in ("recall@10", "ndcg@10", "ndcg@5", "precision@3", "first_relevant_rank",
                                                "reciprocal_rank", "all_evidence_found", "leaked")},
                "evidence": [{"vacancy_id": item["vacancy_id"], "found": item["found"]} for item in scores["evidence"]],
                "empty_as_expected": scores.get("empty_as_expected"),
                "expansion": (response["trace"].get("expansion", {}).get("variants")
                              if mode in ("hybrid_expanded", "full") else None),
            }
        per_query.append(row)

    summary = {}
    for mode in modes:
        scored = [row["modes"][mode] for row in per_query if row["has_relevant"]]
        with_evidence = [result for result in scored if result["all_evidence_found"] is not None]
        totals = [run_timings["total"] for run_timings in timings[mode]]
        stages = sorted({stage for run_timings in timings[mode] for stage in run_timings} - {"total"})
        summary[mode] = {
            "label": LABEL[mode],
            "queries_scored": len(scored),
            "recall@10": round(statistics.mean(result["recall@10"] for result in scored), 3),
            "ndcg@10": round(statistics.mean(result["ndcg@10"] for result in scored), 3),
            "ndcg@5": round(statistics.mean(result["ndcg@5"] for result in scored), 3),
            "precision@3": round(statistics.mean(result["precision@3"] for result in scored), 3),
            "mrr": round(statistics.mean(result["reciprocal_rank"] for result in scored), 3),
            "evidence_found": f"{sum(result['all_evidence_found'] for result in with_evidence)}/{len(with_evidence)}",
            "leaked_queries": sum(1 for row in per_query if row["modes"][mode]["leaked"]),
            "empty_ok": f"{sum(1 for row in per_query if row['modes'][mode]['empty_as_expected'])}/"
                        f"{sum(1 for row in per_query if row['modes'][mode]['empty_as_expected'] is not None)}",
            # repeats=0 is a quality-only run (the eval gate): nothing is timed.
            "latency_ms": ({"p50": _percentile(totals, 50), "p95": _percentile(totals, 95), "runs": len(totals)}
                           if totals else {"p50": None, "p95": None, "runs": 0}),
            "stage_p95_ms": {stage: _percentile([run_timings[stage] for run_timings in timings[mode]
                                                 if stage in run_timings], 95)
                             for stage in stages},
        }
    settings = get_settings()
    return {
        "run_at": started.isoformat(timespec="seconds"),
        "duration_s": round((datetime.now(timezone.utc) - started).total_seconds(), 1),
        "split": split, "queries": len(queries), "repeats": repeats,
        "warm": "yes: each (query, mode) ran once before timing; models loaded first",
        "hardware": _hardware(),
        "frozen": {"dataset": "demo", "as_of": snapshot.as_of.isoformat(), "corpus_version": snapshot.corpus_version,
                   "corpus": snapshot.meta.get("provenance", {}).get("version"),
                   "passages": snapshot.meta.get("passage_count"),
                   "embedding": f"{settings.embedding_model_id}@{settings.embedding_model_revision}",
                   "reranker": f"{settings.rerank_model_id}@{settings.rerank_model_revision}",
                   "expansion": "rules-v1 (deterministic, demo mode; no LLM)",
                   "candidate_depth": settings.candidate_depth, "rerank_depth": settings.rerank_depth,
                   "rrf_k": settings.rrf_k, "stale_after_days": settings.stale_after_days,
                   "max_results": settings.max_results},
        "structured_facts": {"filters_ok": sum(row["facts"]["filters_ok"] for row in per_query), "of": len(per_query)},
        "summary": summary,
        "per_query": per_query,
    }


def to_markdown(run: dict) -> str:
    summary = run["summary"]
    hardware = run["hardware"]
    frozen = run["frozen"]
    lines = [
        f"# Benchmark: {run['split']} split, {run['queries']} queries",
        "",
        f"Run {run['run_at']} · {run['duration_s']} s · {run['repeats']} timed repeats per query and mode · warm",
        f"Hardware: {hardware.get('cpu')} · {hardware['cpu_count']} cores · "
        f"{hardware.get('ram_gb', '?')} GB RAM · {hardware['platform']}"
        f"{' · in a container' if hardware['in_container'] else ''}",
        f"Frozen: {frozen['corpus']} (corpus v{frozen['corpus_version']}, {frozen['passages']} passages), "
        f"as of {frozen['as_of']}, expansion {frozen['expansion']}",
        f"Structured facts: parsed filters matched the labels for "
        f"{run['structured_facts']['filters_ok']}/{run['structured_facts']['of']} queries",
        "",
        f"Quality is averaged over the {next(iter(summary.values()))['queries_scored']} queries that have a relevant job.",
        "",
        "| Mode | Recall@10 | nDCG@10 | nDCG@5 | P@3 | MRR | Evidence found | Queries with leaks | Empty as expected | p50 ms | p95 ms |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for stats in summary.values():
        lines.append(f"| {stats['label']} | {stats['recall@10']:.3f} | {stats['ndcg@10']:.3f} | {stats['ndcg@5']:.3f} | "
                     f"{stats['precision@3']:.3f} | {stats['mrr']:.3f} | {stats['evidence_found']} | "
                     f"{stats['leaked_queries']} | {stats['empty_ok']} | {stats['latency_ms']['p50'] or '—'} | "
                     f"{stats['latency_ms']['p95'] or '—'} |")
    lines += ["", "p95 per stage (ms):", ""]
    for stats in summary.values():
        if len(stats["stage_p95_ms"]) > 0:
            lines.append(f"- {stats['label']}: "
                         + ", ".join(f"{stage} {ms}" for stage, ms in stats["stage_p95_ms"].items()))
    lines += ["", "## Per query (nDCG@10; — means no relevant job exists)", "",
              "| Query | " + " | ".join(stats["label"] for stats in summary.values()) + " |",
              "| --- |" + " --- |" * len(summary)]
    for row in run["per_query"]:
        cells = []
        for mode in summary:
            result = row["modes"][mode]
            ndcg = "—" if result["ndcg@10"] is None else f"{result['ndcg@10']:.2f}"
            flags = (("" if result["all_evidence_found"] in (None, True) else " ✗ev")
                     + (" ⚠leak" if result["leaked"] else ""))
            cells.append(ndcg + flags)
        lines.append(f"| {row['id']} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def save(run: dict) -> tuple[Path, Path]:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = run["run_at"].replace(":", "").replace("-", "")[:15]
    json_path = RESULTS_DIR / f"{run['split']}-{stamp}.json"
    json_path.write_text(json.dumps(run, indent=2, default=str) + "\n")
    markdown_path = RESULTS_DIR / f"{run['split']}-latest.md"
    markdown_path.write_text(to_markdown(run))
    return json_path, markdown_path


def make_baseline(run: dict, tolerance: float = 0.02) -> dict:
    """The quality floor for the eval gate, taken from a benchmark run on the test split.

    Only quality is recorded, never latency: timings vary from machine to machine, while the
    rankings are deterministic (pinned models, rule-based expansion, fixed demo snapshot).
    """
    if run["split"] != "test":
        raise ValueError("the baseline must come from the test split")
    keep = ("corpus", "corpus_version", "as_of", "embedding", "reranker", "expansion",
            "candidate_depth", "rerank_depth", "rrf_k", "stale_after_days", "max_results")
    return {
        "about": "Quality floor for tests/quality_gate/test_quality_gate.py. Regenerate deliberately with "
                 "`python -m app.cli benchmark --repeats 0 --update-baseline` and commit the diff with a reason.",
        "from_run": run["run_at"],
        "tolerance": tolerance,
        "frozen": {key: run["frozen"][key] for key in keep},
        "modes": {mode: {metric: stats[metric] for metric in GATED_METRICS}
                  for mode, stats in run["summary"].items()},
    }


def save_baseline(run: dict) -> Path:
    BASELINE_FILE.write_text(json.dumps(make_baseline(run), indent=2) + "\n")
    return BASELINE_FILE
