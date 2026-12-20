"""Select eligible vacancies with SQL and explain every exclusion.

SQL decides dataset, funding window (relative to the dataset clock), board presence
(status open, last successful check within `stale_after_days`) and observation date.
Location is then evaluated per vacancy from the provider's structured fields
(see parse.evaluate_location) so each decision carries a readable reason.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import text

from app.db import engine
from app.search.parse import ParsedQuery, evaluate_location

_SQL = text(
    """
    WITH params AS (
        SELECT CAST(:as_of AS date) AS as_of,
               (CAST(:as_of AS date) + 1)::timestamptz AS as_of_end
    )
    SELECT v.id, v.title, v.company_id, c.canonical_name AS company_name, c.official_domain,
           v.source_url, v.apply_url, v.location_text, v.workplace_type, v.cities, v.country,
           v.published_at, v.published_at_reliable, v.first_seen_at, v.last_seen_at, v.status,
           v.first_seen_at < p.as_of_end                                        AS observed_by_as_of,
           v.last_seen_at >= p.as_of_end - make_interval(days => :stale_days)   AS fresh,
           fe.id AS funding_id, fe.announced_on, fe.stage, fe.amount_text, fe.source_title,
           fe.source_url AS funding_url, fe.corroborating, fe.provenance AS funding_provenance,
           latest.announced_on AS latest_round_on
    FROM vacancies v
    JOIN companies c ON c.id = v.company_id
    CROSS JOIN params p
    LEFT JOIN LATERAL (
        SELECT f.* FROM funding_events f
        WHERE f.company_id = v.company_id
          AND f.announced_on <= p.as_of
          AND (CAST(:window AS integer) IS NULL OR f.announced_on >= p.as_of - CAST(:window AS integer))
        ORDER BY f.announced_on DESC, f.id LIMIT 1
    ) fe ON true
    LEFT JOIN LATERAL (
        SELECT max(f.announced_on) AS announced_on FROM funding_events f
        WHERE f.company_id = v.company_id AND f.announced_on <= p.as_of
    ) latest ON true
    WHERE v.dataset_id = :dataset
    ORDER BY v.id
    """
)


@dataclass
class VacancyRow:
    row: object
    location_status: str
    location_reason: str


@dataclass
class Eligibility:
    eligible: dict[str, VacancyRow]
    excluded: list[dict]
    filters: dict


def select_eligible(dataset_id: str, as_of: date, parsed: ParsedQuery, stale_days: int, include_unresolved: bool = True) -> Eligibility:
    # One SQL query (_SQL above) returns every job in the dataset with a flag per rule: funding in
    # the window, board open, checked recently. Location is then compared in Python (match /
    # mismatch / unresolved). A job failing any rule goes to `excluded` with all its reasons.
    with engine().connect() as conn:
        rows = conn.execute(
            _SQL,
            {"dataset": dataset_id, "as_of": as_of, "window": parsed.funding_within_days, "stale_days": stale_days},
        ).all()
    eligible: dict[str, VacancyRow] = {}
    excluded: list[dict] = []
    for job in rows:
        reasons = []
        if not job.observed_by_as_of:
            reasons.append(f"first observed after the as-of date {as_of}")
        if job.status != "open":
            reasons.append(f"closed on the official board (last seen {job.last_seen_at.date()})")
        elif not job.fresh:
            reasons.append(
                f"stale: last successful board check {job.last_seen_at.date()} is more than {stale_days} days before {as_of}"
            )
        if job.funding_id is None:
            if job.latest_round_on is None:
                reasons.append("no funding event on record")
            else:
                reasons.append(
                    f"latest round {job.latest_round_on} is outside the {parsed.funding_within_days}-day window"
                )
        location_status, location_reason = evaluate_location(parsed.location, job.workplace_type, list(job.cities), job.country)
        if location_status == "mismatch" or (location_status == "unresolved" and not include_unresolved):
            reasons.append(f"location {location_status}: {location_reason}")
        if reasons:
            excluded.append({"vacancy_id": job.id, "title": job.title, "company": job.company_name, "reasons": reasons})
        else:
            eligible[job.id] = VacancyRow(job, location_status, location_reason)
    filters = {
        "dataset": dataset_id,
        "as_of": as_of.isoformat(),
        "funding_within_days": parsed.funding_within_days,
        "board_presence": f"status = open and last successful check within {stale_days} days of as-of",
        "location": parsed.to_dict()["location"],
        "include_unresolved_location": include_unresolved,
        "eligible_vacancies": len(eligible),
        "excluded_vacancies": len(excluded),
    }
    return Eligibility(eligible, excluded, filters)
