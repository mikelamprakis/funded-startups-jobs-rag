"""Deterministic request parsing.

Strict constraints (filter in SQL / eligibility): funding window, workplace type, cities, UK.
Preferences (left in the relevance text for ranking): responsibilities, technologies, seniority.

`relevance_text` is the request with the strict-constraint phrases removed, so words like
"Leeds" or "funding" do not pull in passages about office locations or company news.
The original text is always kept and recorded in the trace.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

# RULE-BASED EXTRACTION. The patterns below pull structured filters (funding window, cities,
# remote/hybrid/on-site, UK, seniority) out of the free-text request with fixed regular
# expressions. This keeps the demo free of API keys and fully deterministic, so the benchmark is
# reproducible, but it only understands phrasings someone wrote a rule for.
# In a production RAG system an LLM would usually assist here: it extracts the same fields as
# schema-constrained JSON (function calling / structured output), the result is validated against
# the allowed values (known cities, workplace types, a sensible window), and these cheap rules act
# as the fast path and the fallback when the LLM is slow, unavailable or returns something invalid.
UK_CITIES = [
    "London", "Manchester", "Leeds", "Bristol", "Birmingham", "Edinburgh", "Glasgow", "Cambridge",
    "Oxford", "Sheffield", "Newcastle", "Liverpool", "Nottingham", "Cardiff", "Belfast", "Bath",
    "Brighton", "York", "Reading", "Milton Keynes",
]
_CITY = "|".join(re.escape(city) for city in UK_CITIES)
_UNIT_DAYS = {"day": 1, "week": 7, "month": 30, "year": 365}

_WINDOW = re.compile(r"\b(?:in|within|during|over)?\s*(?:the\s+)?(?:last|past)\s+(\d+)?\s*(day|week|month|year)s?\b", re.I)
_FUNDING_CLAUSE = re.compile(
    r"\b(?:at\s+|for\s+)?(?:\w+\s+)?(?:startups?|companies|scale-?ups?|firms)\s+(?:that|which|who)\s+"
    r"[^.;]*?\b(?:funding|raised|raise|round|investment|backed)\b[^.;,]*",
    re.I,
)
_RECENTLY_FUNDED = re.compile(r"\b(?:recently\s+)?(?:funded|vc-backed|venture-backed)\b", re.I)
_WORKPLACE = {
    "remote": re.compile(r"\bremote\b", re.I),
    "hybrid": re.compile(r"\bhybrid\b", re.I),
    "onsite": re.compile(r"\b(?:on-?site|office-based|in[- ]office)\b", re.I),
}
_UK = re.compile(r"\b(?:UK|U\.K\.|United Kingdom|Britain)\b", re.I)
_LOCATION_PHRASE = re.compile(
    rf"\b(?:(?:UK|United Kingdom)[- ]?)?(?:remote|hybrid|on-?site|office-based)?"
    rf"(?:\s*(?:,|or|and|/)\s*(?:UK\s+)?(?:remote|hybrid|on-?site|office-based))*"
    rf"\s*(?:\b(?:in|near|around|based in|from)\s+)?(?:{_CITY})(?:\s*(?:,|or|and|/)\s*(?:{_CITY}))*\b"
    rf"|\b(?:UK|United Kingdom)[- ]?(?:remote|hybrid|on-?site|based)\b(?:\s*(?:or|and|/)\s*(?:remote|hybrid|on-?site))*"
    rf"|\b(?:remote|hybrid|on-?site|office-based)\b(?:\s*(?:or|and|/)\s*(?:remote|hybrid|on-?site|office-based))*",
    re.I,
)
_SENIORITY = re.compile(r"\b(junior|graduate|mid[- ]level|senior|staff|lead|principal|head of)\b", re.I)


@dataclass
class LocationConstraint:
    workplace_types: list[str]  # empty = any workplace type
    cities: list[str]
    uk_only: bool


@dataclass
class ParsedQuery:
    original: str
    relevance_text: str
    funding_within_days: int | None
    location: LocationConstraint | None
    seniority_preference: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _tidy(text: str) -> str:
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([.,;:!?])", r"\1", text)
    text = re.sub(r"(^|[.;:!?]\s*)(?:(?:or|and|in|,)\s+)+", r"\1", text, flags=re.I)  # dangling joiners
    # words stranded when a location phrase is removed: "remote in the UK" -> "in the"
    text = re.sub(r"(?:[\s,]+(?:or|and|in|the|fully|based))+\s*([.;:!?]|$)", r"\1", text, flags=re.I)
    text = re.sub(r"([.,;:!?])(?:\s*[.,;:!?])+", r"\1", text)
    text = re.sub(r"^[\s.,;:!?]+", "", text)
    text = re.sub(r"[\s,;:]+$", "", text)
    return text.strip()


def parse_query(text: str) -> ParsedQuery:
    # Finds the funding window ("last 90 days"), then the location phrase (cities, remote/hybrid/
    # on-site, UK). Both are cut out of the text; what's left is `relevance_text`, which retrieval
    # ranks on.
    # Rule-based on purpose (see the note above UK_CITIES). In production an LLM would map messy
    # requests ("up north, not London, somewhere that just closed its A") to these same fields.
    notes: list[str] = []
    window = None
    window_match = _WINDOW.search(text)
    if window_match:
        amount = int(window_match.group(1) or 1)  # "last week" has no number: count it as 1
        window = amount * _UNIT_DAYS[window_match.group(2).lower()]
        notes.append(f"funding window '{window_match.group(0).strip()}' -> {window} days")
    elif _RECENTLY_FUNDED.search(text) or re.search(r"\bfunding\b", text, re.I):
        notes.append("funding mentioned without a window: any funding event on or before the as-of date")

    workplace = [kind for kind, pattern in _WORKPLACE.items() if pattern.search(text)]
    cities = [city for city in UK_CITIES if re.search(rf"\b{re.escape(city)}\b", text, re.I)]
    uk_only = bool(_UK.search(text))
    location = LocationConstraint(workplace, cities, uk_only) if (workplace or cities or uk_only) else None

    relevance = _FUNDING_CLAUSE.sub(" ", text)
    relevance = _WINDOW.sub(" ", relevance)
    relevance = _RECENTLY_FUNDED.sub(" ", relevance)
    relevance = _LOCATION_PHRASE.sub(" ", relevance)
    relevance = _UK.sub(" ", relevance)
    relevance = _tidy(relevance) or text

    seniority = sorted({level.lower() for level in _SENIORITY.findall(text)})
    if seniority:
        notes.append(f"seniority {seniority} kept as a ranking preference, not a filter")
    return ParsedQuery(text, relevance, window, location, seniority, notes)


def evaluate_location(requested: LocationConstraint | None, workplace_type: str | None,
                      cities: list[str], country: str | None) -> tuple[str, str]:
    """Return (status, reason) with status in match | unresolved | mismatch | not_requested.

    Rules: a remote role must be open to the UK (country GB). Hybrid and on-site roles must
    be in one of the requested cities when cities are given. Missing fields give
    `unresolved`, never `match`.
    """
    if requested is None:
        return "not_requested", "no location constraint in the request"
    if workplace_type is None:
        return "unresolved", "the posting does not state remote, hybrid or on-site"
    allowed = requested.workplace_types or (["hybrid", "onsite"] if requested.cities else ["remote", "hybrid", "onsite"])
    if workplace_type not in allowed:
        return "mismatch", f"posting is {workplace_type}; request allows {' or '.join(allowed)}"
    if workplace_type == "remote":
        if country is None:
            return "unresolved", "remote role, but the posting does not say which countries"
        if country != "GB":
            return "mismatch", f"remote role restricted to {country}"
        return "match", "remote role open to the UK"
    if requested.cities:
        if not cities:
            return "unresolved", f"{workplace_type} role with no city stated"
        wanted = {city.lower() for city in requested.cities}
        matching = [city for city in cities if city.lower() in wanted]
        if matching:
            return "match", f"{workplace_type} in {', '.join(matching)}"
        return "mismatch", f"{workplace_type} in {', '.join(cities)}, not {' or '.join(requested.cities)}"
    if requested.uk_only:
        if country is None:
            return "unresolved", "country not stated"
        return ("match", f"{workplace_type} in the UK") if country == "GB" else ("mismatch", f"based in {country}")
    return "match", workplace_type
