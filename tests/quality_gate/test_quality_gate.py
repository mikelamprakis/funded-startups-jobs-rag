"""The eval gate: retrieval quality as a pass/fail test.

Runs all 31 labelled test queries through the keyword baseline and the five search modes
(quality only, no timing; about a minute) and fails if:

1. Hard guarantees break — these must hold in every mode, whatever the ranking does:
   the parser produces the labelled filters, no must-exclude job is ever returned, every
   required quote is on the right card, and the no-match query comes back empty.
2. Quality regresses — Recall@10, nDCG@10 or MRR falls more than `tolerance` (0.02) below
   the committed floor in benchmarks/baseline.json, for any mode.
3. A known behaviour changes — the specific cases the README describes.

Rankings are deterministic (pinned models, rule-based expansion, frozen demo snapshot), so a
failure means something real changed. If the change is intended (e.g. a better chunker or a new
model), regenerate the floor on purpose and commit it with a reason:

    uv run python -m app.cli benchmark --repeats 0 --update-baseline

Needs the seeded demo database and the cached models, like the other integration tests:
    uv run pytest tests/quality_gate -v
"""

import json

import pytest
from sqlalchemy import text

from app.db import engine
from app.evaluation.benchmark import ALL_MODES, BASELINE_FILE, GATED_METRICS, benchmark, make_baseline

pytestmark = [pytest.mark.integration, pytest.mark.eval]

BASELINE = json.loads(BASELINE_FILE.read_text())


@pytest.fixture(scope="module")
def run():
    """One quality-only benchmark run, shared by every check below."""
    try:
        with engine().connect() as conn:
            conn.execute(text("SELECT 1 FROM datasets WHERE id = 'demo'"))
    except Exception as e:  # pragma: no cover
        pytest.skip(f"database not available: {e}")
    return benchmark("test", repeats=0)


def _ranking(run, query_id, mode):
    row = next(row for row in run["per_query"] if row["id"] == query_id)
    return row["modes"][mode]["ranking"]


# --- 0. Are we comparing like with like? ----------------------------------------------------

# The baseline numbers only mean something for the exact setup they came from (corpus, models,
# search settings). If any of these changed, re-baseline deliberately instead of comparing.
def test_frozen_setup_matches_the_baseline(run):
    now = make_baseline(run)["frozen"]
    assert now == BASELINE["frozen"], "setup changed since the baseline; re-baseline on purpose (see module docstring)"


# --- 1. Hard guarantees: must hold in every mode -------------------------------------------

# For every labelled query, the parser extracts exactly the filters the label expects
# (funding window, workplace types, cities, UK only).
def test_parser_produces_the_labelled_filters(run):
    wrong = [row["id"] for row in run["per_query"] if not row["facts"]["filters_ok"]]
    assert wrong == [], f"parsed filters differ from the labels for: {wrong}"


# In every mode, no job a label marks as "must exclude" (stale, closed, wrong location, round too
# old) ever appears in the results. Ranking can change; this must not.
@pytest.mark.parametrize("mode", ALL_MODES)
def test_no_excluded_job_is_ever_returned(run, mode):
    leaks = {row["id"]: row["modes"][mode]["leaked"] for row in run["per_query"] if row["modes"][mode]["leaked"]}
    assert leaks == {}, f"{mode} returned jobs that must be excluded: {leaks}"


# In every mode, each relevant job's expected passage is among the quotes on its card, so the
# result shows the evidence for why it matched.
@pytest.mark.parametrize("mode", ALL_MODES)
def test_every_required_quote_is_shown(run, mode):
    missing = [row["id"] for row in run["per_query"] if row["modes"][mode]["all_evidence_found"] is False]
    assert missing == [], f"{mode} lost the expected evidence passage for: {missing}"


# Queries with no eligible job (e.g. a city with no roles) return nothing in every mode, rather
# than the closest-looking wrong jobs.
@pytest.mark.parametrize("mode", ALL_MODES)
def test_no_match_queries_come_back_empty(run, mode):
    wrong = [row["id"] for row in run["per_query"] if row["modes"][mode]["empty_as_expected"] is False]
    assert wrong == [], f"{mode} returned results where none should exist: {wrong}"


# --- 2. Quality floor: no regression beyond the tolerance ----------------------------------

# For each mode and each metric (Recall@10, nDCG@10, MRR): today's score may not fall more than
# 0.02 below the committed baseline. This is what catches a change that quietly makes ranking worse.
@pytest.mark.parametrize("mode", ALL_MODES)
@pytest.mark.parametrize("metric", GATED_METRICS)
def test_quality_does_not_regress(run, mode, metric):
    floor = BASELINE["modes"][mode][metric] - BASELINE["tolerance"]
    got = run["summary"][mode][metric]
    assert got >= floor, (
        f"{mode} {metric} fell to {got} (baseline {BASELINE['modes'][mode][metric]}, "
        f"tolerance {BASELINE['tolerance']}). See benchmarks/results for the per-query table."
    )


# --- 3. Known behaviours, as described in the README ---------------------------------------

# A known win: dense and hybrid bury Pennant's Kotlin fraud role, and the reranker puts it back at
# #1 in full mode. If this stops happening, the reranker (or what feeds it) has changed.
def test_reranker_still_recovers_the_kotlin_role(run):
    assert _ranking(run, "q-kotlin-low-latency", "full")[0] == "vac_pennant_fraud"


# A known weakness, pinned so it can't get worse: asked for Ledgerline's roles, full mode ranks the
# look-alike Ledgerloop first, but Ledgerline's only role must stay in the top two. The keyword
# baseline is skipped because it is known to miss this one.
@pytest.mark.parametrize("mode", ALL_MODES[1:])
def test_company_name_query_keeps_the_right_company_near_the_top(run, mode):
    assert "vac_ledgerline_ae" in _ranking(run, "q-ledgerline-roles", mode)[:2]
