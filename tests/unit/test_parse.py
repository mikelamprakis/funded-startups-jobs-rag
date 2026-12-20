"""Request parsing and location rules (app/search/parse.py): what becomes a filter, what stays for ranking."""

from app.search.parse import LocationConstraint, evaluate_location, parse_query

EXAMPLE = (
    "Find senior backend roles at startups that announced funding in the last 90 days. I want "
    "transaction processing, event-driven systems, or reliability work. UK remote or hybrid in "
    "Leeds or Manchester."
)


def test_parse_example_query():
    parsed = parse_query(EXAMPLE)
    assert parsed.funding_within_days == 90
    assert parsed.location.workplace_types == ["remote", "hybrid"]
    assert set(parsed.location.cities) == {"Leeds", "Manchester"} and parsed.location.uk_only
    assert parsed.seniority_preference == ["senior"]
    relevance = parsed.relevance_text.lower()
    assert "transaction processing" in relevance and "senior" in relevance
    for gone in ("leeds", "manchester", "90 days", "funding", "remote", "hybrid"):
        assert gone not in relevance


def test_parse_months_window():
    assert parse_query("backend jobs at companies that raised funding in the past 3 months").funding_within_days == 90


def test_location_rules():
    requested = LocationConstraint(["remote", "hybrid"], ["Leeds", "Manchester"], True)
    assert evaluate_location(requested, "hybrid", ["Leeds"], "GB")[0] == "match"
    assert evaluate_location(requested, "hybrid", ["Bristol"], "GB")[0] == "mismatch"
    assert evaluate_location(requested, "onsite", ["Leeds"], "GB")[0] == "mismatch"
    assert evaluate_location(requested, "remote", [], "GB")[0] == "match"
    assert evaluate_location(requested, "remote", [], None)[0] == "unresolved"
    assert evaluate_location(requested, None, [], None)[0] == "unresolved"
    assert evaluate_location(requested, "hybrid", [], "GB")[0] == "unresolved"
    assert evaluate_location(None, None, [], None)[0] == "not_requested"


def test_relevance_text_drops_stranded_location_words():
    assert parse_query("iOS developer with SwiftUI, remote in the UK.").relevance_text == "iOS developer with SwiftUI."
    assert parse_query("Rust firmware engineer, fully remote in the UK.").relevance_text == "Rust firmware engineer."
    assert parse_query(
        "Senior backend engineer for card transaction processing, remote UK, at companies that raised in the last year."
    ).relevance_text == "Senior backend engineer for card transaction processing"
