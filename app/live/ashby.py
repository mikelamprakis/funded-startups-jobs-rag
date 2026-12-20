"""Ashby public job-posting API (documented at developers.ashbyhq.com, "Public Job Posting API").

GET https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=false returns every
listed job on the board in one response, so an HTTP 200 with a valid `jobs` list is a complete
read of the board. Anything else is a failed read, and a failed read must never close a job.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import httpx

from app.live.http import FetchResult, fetch
from app.search.parse import UK_CITIES

API = "https://api.ashbyhq.com/posting-api/job-board/{board}"
_UK_NAMES = {"united kingdom", "uk", "gb", "gbr", "great britain", "england", "scotland", "wales",
             "northern ireland"}
_UK_TEXT = re.compile(r"\b(?:UK|U\.K\.|United Kingdom|England|Scotland|Wales|Northern Ireland|"
                      + "|".join(re.escape(city) for city in UK_CITIES) + r")\b", re.I)
_WORKPLACE = {"onsite": "onsite", "hybrid": "hybrid", "remote": "remote"}


@dataclass
class BoardRead:
    board: str
    fetch: FetchResult
    complete: bool
    jobs: list[dict] = field(default_factory=list)   # normalised, UK-scoped
    skipped_out_of_scope: int = 0
    skipped_unlisted: int = 0
    error: str | None = None


def read_board(client: httpx.Client, board: str, **fetch_kw) -> BoardRead:
    result = fetch(client, API.format(board=board), params={"includeCompensation": "false"}, **fetch_kw)
    if not result.ok:
        return BoardRead(board, result, complete=False, error=result.error)
    try:
        data = json.loads(result.body)
        jobs = data["jobs"]
        if not isinstance(jobs, list):
            raise TypeError("'jobs' is not a list")
    except (ValueError, KeyError, TypeError) as e:
        return BoardRead(board, result, complete=False, error=f"unexpected response: {e}")
    read = BoardRead(board, result, complete=True)
    for job in jobs:
        if job.get("isListed") is False:
            read.skipped_unlisted += 1
            continue
        vacancy = normalise_job(board, job)
        if vacancy is None:
            read.skipped_out_of_scope += 1
        else:
            read.jobs.append(vacancy)
    return read


def _country(name: str | None) -> str | None:
    if not name:
        return None
    return "GB" if name.strip().lower() in _UK_NAMES else name.strip()


def normalise_job(board: str, job: dict) -> dict | None:
    """Map one Ashby job to our vacancy fields, or None if it has no UK location."""
    places = [(job.get("location"), (job.get("address") or {}).get("postalAddress") or {})]
    for secondary in job.get("secondaryLocations") or []:
        places.append((secondary.get("location"), (secondary.get("address") or {}).get("postalAddress") or {}))
    countries, cities, texts = [], [], []
    for text, address in places:
        if text:
            texts.append(text)
        country = _country(address.get("addressCountry"))
        if country is None and text and _UK_TEXT.search(text):
            country = "GB"
        countries.append(country)
        if country == "GB":
            for name in [address.get("addressLocality"), text]:
                for city in UK_CITIES:
                    if name and re.search(rf"\b{re.escape(city)}\b", name, re.I) and city not in cities:
                        cities.append(city)
    workplace_type = _WORKPLACE.get((job.get("workplaceType") or "").lower())
    if workplace_type is None and job.get("isRemote") is True:
        workplace_type = "remote"
    in_uk = "GB" in countries
    if not in_uk and not (workplace_type == "remote" and all(country is None for country in countries)):
        return None
    return {
        "provider": "ashby",
        "provider_job_id": job["id"],
        "source_url": job.get("jobUrl") or f"https://jobs.ashbyhq.com/{board}/{job['id']}",
        "apply_url": job.get("applyUrl") or job.get("jobUrl") or f"https://jobs.ashbyhq.com/{board}/{job['id']}",
        "title": job["title"].strip(),
        "location_text": " / ".join(dict.fromkeys(texts)) or None,
        "workplace_type": workplace_type,
        "cities": cities,
        "country": "GB" if in_uk else None,
        "provider_published_at": job.get("publishedAt"),
        "html": job.get("descriptionHtml") or f"<p>{job.get('descriptionPlain') or ''}</p>",
    }
