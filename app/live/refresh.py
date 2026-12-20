"""Refresh the `live` dataset from the reviewed sources.

Phase 1, fetch (committed as it goes, so the audit trail survives a later failure):
  1. Read each investor feed. Every attempt is a `fetch_runs` row; every body is a `raw_documents` row.
  2. Parse round announcements and resolve each company against data/live/companies.json:
       matched + verified board  -> 'matched'
       anything uncertain        -> 'review' plus a `review_items` row (never guessed)
       not a round               -> 'not_a_round'
  3. Read the Ashby board of every verified company with at least one matched announcement.

Phase 2, publish (one transaction, through app.ingest.seed):
  4. Merge announcements about the same round (same company, within ROUND_MERGE_DAYS) into one
     funding event; the others stay as corroborating sources.
  5. Reconcile each board:
       complete read -> seen jobs are open with last_seen = now; open jobs missing from the board
                        are closed (last_seen unchanged)
       failed read   -> nothing changes; the jobs keep their old last_seen and turn stale on their own
  6. seed() writes new revisions only for changed text, reuses embeddings, and publishes a new
     snapshot atomically. The live dataset has no fixed date, so searches use the current time.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import session
from app.retrieval.embeddings import Embedder
from app.ingest.seed import seed
from app.live.ashby import BoardRead, read_board
from app.live.feeds import Announcement, parse_feed
from app.live.http import FetchResult, fetch
from app.live.resolve import LIVE_DIR, index_companies, load_json, match, norm

log = logging.getLogger(__name__)
ROUND_MERGE_DAYS = 30
PUBLISHED_TOLERANCE = timedelta(hours=1)


def _store_raw(db: Session, result: FetchResult) -> int | None:
    if result.body is None:
        return None
    content_hash = hashlib.sha256(result.body.encode()).hexdigest()
    return db.execute(
        text("""INSERT INTO raw_documents (url, content_type, content_hash, body) VALUES (:u, :ct, :h, :b)
                ON CONFLICT (content_hash) DO UPDATE SET url = raw_documents.url RETURNING id"""),
        {"u": result.url, "ct": result.content_type, "h": content_hash, "b": result.body},
    ).scalar_one()


def _log_run(db: Session, dataset: str, kind: str, key: str, result: FetchResult, started: datetime, ok: bool,
             complete: bool, items: int | None, error: str | None) -> None:
    db.execute(
        text("""INSERT INTO fetch_runs (dataset_id, source_kind, source_key, url, started_at, finished_at, status,
                    complete, attempts, http_status, item_count, error, raw_document_id)
                VALUES (:d, :k, :key, :u, :st, now(), :status, :c, :a, :hs, :n, :e, :raw)"""),
        {"d": dataset, "k": kind, "key": key, "u": result.url, "st": started, "status": "ok" if ok else "failed",
         "c": complete, "a": result.attempts, "hs": result.status, "n": items, "e": error, "raw": _store_raw(db, result)},
    )


def _review(db: Session, dataset: str, kind: str, subject: str, detail: dict) -> None:
    db.execute(
        text("""INSERT INTO review_items (dataset_id, kind, subject_key, detail) VALUES (:d, :k, :s, CAST(:det AS jsonb))
                ON CONFLICT (dataset_id, kind, subject_key)
                DO UPDATE SET detail = EXCLUDED.detail, status = 'open', updated_at = now()"""),
        {"d": dataset, "k": kind, "s": subject, "det": json.dumps(detail, default=str)},
    )


def _resolve_review(db: Session, dataset: str, kind: str, subject: str) -> None:
    db.execute(text("""UPDATE review_items SET status = 'resolved', updated_at = now()
                      WHERE dataset_id = :d AND kind = :k AND subject_key = :s AND status = 'open'"""),
              {"d": dataset, "k": kind, "s": subject})


def _ensure_dataset(db: Session, dataset: str) -> None:
    db.execute(text("""INSERT INTO datasets (id, kind, description, fixed_as_of) VALUES (:d, 'live', :desc, NULL)
                      ON CONFLICT (id) DO NOTHING"""),
              {"d": dataset, "desc": "Live data: investor feeds and Ashby job boards, refreshed on demand."})


def _record_announcement(db: Session, dataset: str, announcement: Announcement, company_index: dict, now: datetime) -> str:
    company = match(announcement.company_name, company_index) if announcement.is_round else None
    if not announcement.is_round:
        resolution, note = "not_a_round", "headline has no raise verb"
    elif announcement.company_name is None:
        resolution, note = "review", "headline does not start with a short company name"
        _review(db, dataset, "unclear_headline", announcement.id, {"title": announcement.title, "source_url": announcement.source_url})
    elif company is None:
        resolution, note = "review", f"'{announcement.company_name}' is not in data/live/companies.json"
        _review(db, dataset, "unknown_company", norm(announcement.company_name),
                {"company_name": announcement.company_name, "title": announcement.title, "source_url": announcement.source_url,
                 "action": "find the official domain and run `python -m app.cli verify-company`"})
    elif not company["board_verified"]:
        resolution, note = "review", f"{company['canonical_name']}: board not verified"
        _review(db, dataset, "unverified_board", company["id"],
                {"company": company["canonical_name"], "board": company["board_id"],
                 "why": company.get("verification_note", "no evidence that the official site links to the board")})
    else:
        resolution, note = "matched", f"matched {company['id']} by name"
        _resolve_review(db, dataset, "unknown_company", norm(announcement.company_name))
    db.execute(
        text("""INSERT INTO announcements (id, dataset_id, source_key, source_url, title, published_on, raw_text,
                    company_name, amount_text, stage, observed_at, company_id, resolution, resolution_note)
                VALUES (:id, :d, :src, :url, :t, :published, :raw, :name, :amt, :stage, :obs, NULL, :res, :note)
                ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, raw_text = EXCLUDED.raw_text,
                    company_name = EXCLUDED.company_name, amount_text = EXCLUDED.amount_text,
                    stage = EXCLUDED.stage, resolution = EXCLUDED.resolution,
                    resolution_note = EXCLUDED.resolution_note"""),
        {"id": announcement.id, "d": dataset, "src": announcement.source_key, "url": announcement.source_url, "t": announcement.title, "published": announcement.published_on,
         "raw": announcement.raw_text, "name": announcement.company_name, "amt": announcement.amount_text, "stage": announcement.stage, "obs": now,
         "res": resolution, "note": note},
    )
    return resolution


def _matched_company_ids(db: Session, dataset: str, company_index: dict) -> dict[str, list]:
    """announcements already stored, re-resolved against the current mapping file."""
    rows = db.execute(text("""SELECT * FROM announcements WHERE dataset_id = :d AND resolution <> 'not_a_round'
                             ORDER BY published_on, id"""), {"d": dataset}).mappings().all()
    by_company: dict[str, list] = {}
    for row in rows:
        company = match(row["company_name"], company_index)
        if company and company["board_verified"]:
            by_company.setdefault(company["id"], []).append(dict(row))
    return by_company


def merge_rounds(company_id: str, announcements: list[dict], merge_days: int = ROUND_MERGE_DAYS) -> list[dict]:
    """Group one company's announcements into rounds; the earliest post is the primary source."""
    events: list[dict] = []
    for item in sorted(announcements, key=lambda row: (row["published_on"], row["id"])):
        current = events[-1] if events else None
        if current and (item["published_on"] - current["_first"]).days <= merge_days:
            current["corroborating"].append({"title": item["title"], "url": item["source_url"], "source": item["source_key"]})
            current["stage"] = current["stage"] or item["stage"]
            current["amount_text"] = current["amount_text"] or item["amount_text"]
            current["observed_at"] = min(current["observed_at"], item["observed_at"].isoformat())
            continue
        events.append({
            "id": "fe_live_" + hashlib.sha256(f"{company_id}|{item['id']}".encode()).hexdigest()[:16],
            "company_id": company_id, "announced_on": item["published_on"].isoformat(), "stage": item["stage"],
            "amount_text": item["amount_text"], "source_title": item["title"], "source_url": item["source_url"],
            "corroborating": [], "observed_at": item["observed_at"].isoformat(), "raw_text": item["raw_text"],
            "_first": item["published_on"],
        })
    for event in events:
        event.pop("_first")
    return events


def _existing_vacancies(db: Session, company_id: str) -> dict[str, dict]:
    rows = db.execute(
        text("""SELECT v.*, r.raw_html FROM vacancies v LEFT JOIN vacancy_revisions r ON r.id = v.current_revision_id
                WHERE v.company_id = :c"""), {"c": company_id}).mappings().all()
    return {row["id"]: dict(row) for row in rows}


def _iso(value) -> str | None:
    return value.isoformat() if value else None


def reconcile(company_id: str, board: str, read: BoardRead, existing: dict[str, dict], now: datetime) -> tuple[list[dict], dict]:
    """Turn one board read into vacancy records for seed(). Returns (records, counts)."""
    counts = {"new": 0, "seen": 0, "closed": 0, "reopened": 0, "kept_after_failure": 0}
    if not read.complete:
        counts["kept_after_failure"] = sum(1 for vacancy in existing.values() if vacancy["status"] == "open")
        return [], counts  # a failed or partial read changes nothing
    records = []
    seen = set()
    for job in read.jobs:
        vacancy_id = f"live_ashby_{board}_{job['provider_job_id']}"
        seen.add(vacancy_id)
        old = existing.get(vacancy_id)
        first_seen = old["first_seen_at"] if old else now
        published = datetime.fromisoformat(job["provider_published_at"].replace("Z", "+00:00")) if job.get("provider_published_at") else None
        counts["new" if not old else "reopened" if old["status"] == "closed" else "seen"] += 1
        records.append({
            "id": vacancy_id, "company_id": company_id, "provider": "ashby", "provider_job_id": job["provider_job_id"],
            "source_url": job["source_url"], "apply_url": job["apply_url"], "title": job["title"],
            "location_text": job["location_text"], "workplace_type": job["workplace_type"], "cities": job["cities"],
            "country": job["country"], "published_at": _iso(published),
            # Trust the provider's date only if it is not later than our own first observation.
            "published_at_reliable": published is not None and published <= first_seen + PUBLISHED_TOLERANCE,
            "first_seen_at": _iso(first_seen), "last_seen_at": _iso(now), "status": "open", "html": job["html"],
        })
    for vacancy_id, old in existing.items():
        if vacancy_id in seen or old["status"] == "closed":
            continue
        counts["closed"] += 1
        records.append({
            "id": vacancy_id, "company_id": company_id, "provider": old["provider"], "provider_job_id": old["provider_job_id"],
            "source_url": old["source_url"], "apply_url": old["apply_url"], "title": old["title"],
            "location_text": old["location_text"], "workplace_type": old["workplace_type"], "cities": list(old["cities"]),
            "country": old["country"], "published_at": _iso(old["published_at"]),
            "published_at_reliable": old["published_at_reliable"], "first_seen_at": _iso(old["first_seen_at"]),
            "last_seen_at": _iso(old["last_seen_at"]), "status": "closed", "html": old["raw_html"] or "",
        })
    return records, counts


def refresh(client: httpx.Client, dataset: str = "live", base: Path = LIVE_DIR, now: datetime | None = None,
            embedder: Embedder | None = None, fetch_kw: dict | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    fetch_kw = fetch_kw or {}
    sources = load_json("sources.json", base)
    companies = load_json("companies.json", base)["companies"]
    company_index = index_companies(companies)
    by_id = {company["id"]: company for company in companies}
    summary: dict = {"dataset": dataset, "at": now.isoformat(timespec="seconds"), "feeds": {}, "boards": {}}

    # ---- phase 1: fetch -------------------------------------------------------------------
    with session() as db:
        _ensure_dataset(db, dataset)
    # WordPress feeds page with ?paged=N; `pages` in sources.json says how far back to read.
    pages = [(feed["key"] if page == 1 else f"{feed['key']}#p{page}", feed["key"],
              feed["feed_url"] if page == 1 else f"{feed['feed_url']}?paged={page}")
             for feed in sources["investor_feeds"] for page in range(1, feed.get("pages", 1) + 1)]
    for run_key, source_key, url in pages:
        started = datetime.now(timezone.utc)
        result = fetch(client, url, **fetch_kw)
        with session() as db:
            if not result.ok:
                _log_run(db, dataset, "investor_feed", run_key, result, started, False, False, None, result.error)
                summary["feeds"][run_key] = {"status": "failed", "error": result.error}
                continue
            try:
                announcements = parse_feed(result.body, source_key)
            except Exception as e:  # malformed XML: a failed read, previous announcements stay
                _log_run(db, dataset, "investor_feed", run_key, result, started, False, False, None, f"parse: {e}")
                summary["feeds"][run_key] = {"status": "failed", "error": f"parse: {e}"}
                continue
            tally: dict[str, int] = {}
            for announcement in announcements:
                resolution = _record_announcement(db, dataset, announcement, company_index, now)
                tally[resolution] = tally.get(resolution, 0) + 1
            _log_run(db, dataset, "investor_feed", run_key, result, started, True, True, len(announcements), None)
            summary["feeds"][run_key] = {"status": "ok", "items": len(announcements), **tally}

    with session() as db:
        matched = _matched_company_ids(db, dataset, company_index)
    reads: dict[str, BoardRead] = {}
    for company_id in matched:
        company = by_id[company_id]
        started = datetime.now(timezone.utc)
        read = read_board(client, company["board_id"], **fetch_kw)
        reads[company_id] = read
        with session() as db:
            _log_run(db, dataset, "job_board", f"ashby:{company['board_id']}", read.fetch, started, read.complete,
                     read.complete, len(read.jobs) if read.complete else None, read.error)

    # ---- phase 2: publish -----------------------------------------------------------------
    events, vacancies = [], []
    with session() as db:
        for company_id, announcements in matched.items():
            events += merge_rounds(company_id, announcements)
            company = by_id[company_id]
            new_records, counts = reconcile(company_id, company["board_id"], reads[company_id], _existing_vacancies(db, company_id), now)
            vacancies += new_records
            summary["boards"][company["board_id"]] = {
                "status": "ok" if reads[company_id].complete else "failed", "error": reads[company_id].error,
                "uk_jobs": len(reads[company_id].jobs), "out_of_scope": reads[company_id].skipped_out_of_scope, **counts}
        fixture = {
            "dataset": {"id": dataset, "kind": "live", "description": "Live data: investor feeds and Ashby job boards.",
                        "fixed_as_of": None,
                        "provenance": {"label": "live", "version": f"live-{now:%Y%m%dT%H%M%SZ}",
                                       "sources": [feed["key"] for feed in sources["investor_feeds"]] + ["ashby"]}},
            "companies": [{field: by_id[company_id][field] for field in ("id", "canonical_name", "official_domain", "aliases",
                                                       "uk_location_evidence", "board_provider", "board_id",
                                                       "board_verified")} for company_id in matched],
            "funding_events": events,
            "vacancies": vacancies,
        }
        summary["published"] = seed(db, fixture, embedder)
        for company_id in matched:
            company = by_id[company_id]
            db.execute(text("UPDATE companies SET careers_url = :u, board_evidence = CAST(:e AS jsonb) WHERE id = :id"),
                      {"u": company.get("careers_url"), "e": json.dumps(company.get("board_evidence", [])), "id": company_id})
            db.execute(text("UPDATE announcements SET company_id = :c WHERE id = ANY(:ids)"),
                      {"c": company_id, "ids": [item["id"] for item in matched[company_id]]})
        summary["funding_events"] = len(events)
        summary["review_open"] = db.execute(text("SELECT count(*) FROM review_items WHERE dataset_id = :d AND status = 'open'"),
                                           {"d": dataset}).scalar_one()
    log.info("refresh %s", summary)
    return summary


def status(dataset: str = "live") -> dict:
    """Latest read of every source, and the open review items."""
    with session() as db:
        runs = db.execute(text("""SELECT DISTINCT ON (source_key) source_key, source_kind, url, status, complete, attempts,
                                     http_status, item_count, error, started_at, finished_at
                                 FROM fetch_runs WHERE dataset_id = :d ORDER BY source_key, started_at DESC"""),
                         {"d": dataset}).mappings().all()
        last_ok = dict(db.execute(text("""SELECT source_key, max(finished_at) FROM fetch_runs
                                         WHERE dataset_id = :d AND status = 'ok' GROUP BY source_key"""),
                                 {"d": dataset}).all())
        review = db.execute(text("""SELECT kind, subject_key, detail, created_at, updated_at FROM review_items
                                   WHERE dataset_id = :d AND status = 'open' ORDER BY kind, subject_key"""),
                           {"d": dataset}).mappings().all()
    return {"dataset": dataset,
            "sources": [{**dict(run), "last_ok_at": last_ok.get(run["source_key"])} for run in runs],
            "review": [dict(item) for item in review]}
