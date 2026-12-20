"""Query expansion: a few rephrasings of the request, so retrieval does not depend on one wording.

Demo mode uses a deterministic, hand-written rule set (`rules-v1`) so benchmark runs are
reproducible and need no API key. Each rule recognises a common way of describing a kind of
work and supplies an alternative way of saying it. A variant is the relevance text with that
one phrase replaced, so everything else in the request, including exact identifiers such as
"Kafka" or "node.js", is kept word for word. Constraints (funding window, location) were
already removed by the parser and are enforced in SQL, so expansion cannot change them.

Rules:
- The original relevance text is always variant q0.
- At most `max_variants` extra variants, one per matched rule. Rules about the work itself
  (responsibilities and domain, tier 0) come before job-family words such as "backend" or
  "frontend" (tier 1), because responsibilities are what distinguish similar roles. Within a tier,
  variants follow the order the phrases appear in the request.
- Variants that normalise to the same text as an earlier one are dropped.

The table is general hiring vocabulary, not tuned to the demo corpus; it is a documented
assumption that this vocabulary is reasonable, and the benchmark measures whether it helps.
An LLM implementation could be added behind the same `Expansion` shape, and the trace always
names the implementation used.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

IMPLEMENTATION = "rules-v1"


@dataclass(frozen=True)
class Rule:
    name: str
    pattern: re.Pattern
    rewrite: str
    tier: int = 0  # 0 = responsibility or domain, 1 = job family


def _r(name: str, pattern: str, rewrite: str, tier: int = 0) -> Rule:
    return Rule(name, re.compile(pattern, re.I), rewrite, tier)


# List order does not matter: variants are ordered by tier, then by position in the request.
RULES: list[Rule] = [
    _r("transaction-processing", r"\b(?:transaction|payments?) processing\b",
       "payment flows, ledgers, reconciliation and settlement"),
    _r("event-driven", r"\bevent[- ]driven(?: systems?| architectures?| services?)?|\bevent streaming\b",
       "producers and consumers on event streams and message queues"),
    _r("reliability", r"\b(?:site )?reliability(?: work| engineering)?\b|\bSRE\b",
       "on-call, incident response, observability and uptime"),
    _r("payments", r"\bpayments?\b(?! processing| flows?)",
       "card transactions, payouts and money movement"),
    _r("settlement", r"\bsettlement\b", "clearing, reconciliation and payouts"),
    _r("ledger", r"\bledgers?\b", "double-entry accounting and balances"),
    _r("data-engineering", r"\bdata engineering\b|\bdata pipelines?\b",
       "ETL, batch and streaming pipelines and the data warehouse"),
    _r("machine-learning", r"\bmachine learning\b|\bML\b", "training, evaluating and serving models"),
    _r("infrastructure", r"\b(?:cloud )?infrastructure\b|\bplatform engineering\b|\bdevops\b",
       "infrastructure as code, CI/CD and deployment"),
    _r("frontend", r"\bfront[- ]?end\b", "user interface and web application", tier=1),
    _r("backend", r"\bback[- ]?end\b", "server-side services and APIs", tier=1),
    _r("security", r"\b(?:application |cyber)?security\b", "threat modelling, vulnerabilities and access control"),
    _r("mobile", r"\bmobile\b|\b(?:iOS|Android)\b", "native apps on phones", tier=1),
]


@dataclass
class Variant:
    id: str
    text: str
    source: str  # "original" or the rule name
    replaced: str | None = None  # the phrase the rule rewrote


@dataclass
class Expansion:
    implementation: str
    status: str  # "ok", "disabled" or "unavailable"
    variants: list[Variant] = field(default_factory=list)
    max_variants: int = 0
    error: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def expand(relevance_text: str, max_variants: int) -> Expansion:
    # The original text is always q0. Each rule that recognises a phrase ("transaction processing")
    # makes one rewording by swapping in an alternative; duplicates are dropped, at most
    # `max_variants` are kept.
    variants = [Variant("q0", relevance_text, "original")]
    seen = {_norm(relevance_text)}
    hits = []
    for rule in RULES:
        match = rule.pattern.search(relevance_text)
        if match:
            hits.append((rule.tier, match.start(), rule, match))
    for _, _, rule, match in sorted(hits, key=lambda hit: (hit[0], hit[1])):
        if len(variants) > max_variants:
            break
        text = relevance_text[: match.start()] + rule.rewrite + relevance_text[match.end():]
        key = _norm(text)
        if key in seen:
            continue
        seen.add(key)
        variants.append(Variant(f"q{len(variants)}", text, rule.name, match.group(0)))
    return Expansion(IMPLEMENTATION, "ok", variants, max_variants)


def original_only(relevance_text: str, status: str, error: str | None = None) -> Expansion:
    """Used when expansion is switched off or fails: search continues with the original."""
    return Expansion(IMPLEMENTATION, status, [Variant("q0", relevance_text, "original")], 0, error)
