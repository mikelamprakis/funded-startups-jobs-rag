"""The labelled queries must stay consistent with the demo corpus.

These checks read only the fixture files, so they need no database and run no search.
"""

import html
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CORPUS = json.loads((ROOT / "data/demo/corpus.json").read_text())
LABELS = json.loads((ROOT / "data/demo/queries.json").read_text())
VACANCIES = {vacancy["id"]: vacancy for vacancy in CORPUS["vacancies"]}
QUERIES = LABELS["queries"]


def _text(raw: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw)))


# The labels were written for one version of the demo corpus. If the corpus changes, the labels
# may no longer be true, so this fails until both are updated together.
def test_label_file_matches_corpus_version():
    assert LABELS["corpus_version"] == CORPUS["dataset"]["provenance"]["version"]


# No duplicate query IDs, at least 30 test queries, and no test query labelled after seeing the
# results (that would bias the labels towards whatever the system already returns).
def test_ids_unique_and_benchmark_size():
    ids = [labelled["id"] for labelled in QUERIES]
    assert len(ids) == len(set(ids))
    assert sum(labelled["split"] == "test" for labelled in QUERIES) >= 30
    assert not any(labelled["labelled_after_results"] for labelled in QUERIES if labelled["split"] == "test")


# One run per labelled query. Checks that the label itself makes sense: every graded job exists
# and has a reason, grades are 0-3, each expected quote really appears in that job's advert, an
# excluded job isn't also graded, a "no match" query has no relevant jobs, and the expected
# filters have all four fields.
@pytest.mark.parametrize("labelled", QUERIES, ids=lambda labelled: labelled["id"])
def test_query_is_consistent(labelled):
    assert labelled["split"] in {"dev", "test"}
    assert set(labelled["labels"]) == set(labelled["reasons"]), "every grade needs a reason"
    for vacancy_id, grade in labelled["labels"].items():
        assert vacancy_id in VACANCIES, vacancy_id
        assert grade in {0, 1, 2, 3}
    for evidence in labelled["expected_evidence"]:
        assert labelled["labels"].get(evidence["vacancy_id"], 0) >= 2, "evidence is only expected for relevant jobs"
        assert evidence["contains"] in _text(VACANCIES[evidence["vacancy_id"]]["html"]), evidence
    assert set(labelled["must_exclude"]) == set(labelled["exclusion_reasons"])
    for vacancy_id in labelled["must_exclude"]:
        assert vacancy_id in VACANCIES, vacancy_id
        assert vacancy_id not in labelled["labels"], "an excluded job should not also be graded"
    if labelled["expect_empty"]:
        assert not labelled["labels"]
    assert set(labelled["expected_filters"]) == {"funding_within_days", "workplace_types", "cities", "uk_only"}
