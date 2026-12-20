"""Live ingestion against a mocked network (httpx.MockTransport): no real request is ever sent.

Uses its own dataset, `live_test`, with its own companies and boards, so it never touches the
demo or a real `live` dataset. Needs Postgres and the cached embedding model, like the other
integration tests.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import text

import app.retrieval.snapshot as snapshot_module
from app.db import engine, session
from app.live.feeds import parse_title
from app.live.http import fetch, make_client
from app.live.refresh import refresh
from app.search.service import search

pytestmark = pytest.mark.integration
DATASET = "live_test"
START = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
NO_WAIT = {"sleep": lambda seconds: None, "backoff": 0}
# Live searches use "today". Pin it a few days after START, so the fake boards' roles don't
# turn stale (14 days) just because the tests are run weeks after they were written.
SEARCH_DAY = START + timedelta(days=3)


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return SEARCH_DAY.astimezone(tz) if tz else SEARCH_DAY.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def frozen_search_clock(monkeypatch):
    monkeypatch.setattr(snapshot_module, "datetime", _FrozenDatetime)

SOURCES = {
    "investor_feeds": [
        {"key": "feed_a", "name": "Feed A", "feed_url": "https://feed-a.test/feed/"},
        {"key": "feed_b", "name": "Feed B", "feed_url": "https://feed-b.test/feed/"},
    ],
    "job_board": {"provider": "ashby"},
}
COMPANIES = {"companies": [
    {"id": "t_alpha", "canonical_name": "Alphaledger", "aliases": ["Alphaledger Ltd"], "official_domain": "alpha.test",
     "careers_url": "https://alpha.test/careers", "board_provider": "ashby", "board_id": "t-alpha",
     "board_verified": True, "board_evidence": [{"claim": "careers page links to the board",
                                                  "source_url": "https://alpha.test/careers"}],
     "uk_location_evidence": []},
    {"id": "t_beta", "canonical_name": "Betaworks Test", "aliases": [], "official_domain": "beta.test",
     "board_provider": "ashby", "board_id": "t-beta", "board_verified": False, "board_evidence": [],
     "uk_location_evidence": []},
]}


def rss(items: list[tuple[str, str, str]]) -> str:
    body = "".join(f"<item><title>{title}</title><link>{link}</link><guid>{link}</guid><pubDate>{published}</pubDate>"
                   f"<description>{title}. More details.</description></item>" for title, link, published in items)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'


FEED_A = rss([
    ("Alphaledger raises £5m Series A to automate reconciliation", "https://feed-a.test/alpha", "Mon, 16 Nov 2026 10:00:00 +0000"),
    ("Gammacorp raises $3M seed", "https://feed-a.test/gamma", "Tue, 17 Nov 2026 10:00:00 +0000"),
    ("Betaworks Test raises £1m", "https://feed-a.test/beta", "Tue, 17 Nov 2026 11:00:00 +0000"),
    ("Introducing our new partner", "https://feed-a.test/partner", "Wed, 18 Nov 2026 10:00:00 +0000"),
])
FEED_B = rss([
    ("Alphaledger secures £5m to fix month-end", "https://feed-b.test/alpha", "Thu, 19 Nov 2026 10:00:00 +0000"),
])


def job(job_id: str, title: str, description: str, *, country="United Kingdom", city="London", workplace="Hybrid", published="2026-11-20T10:00:00Z"):
    posting = {"id": job_id, "title": title, "location": city, "secondaryLocations": [], "isListed": True,
         "isRemote": workplace == "Remote", "workplaceType": workplace,
         "address": {"postalAddress": {"addressCountry": country, "addressLocality": city}},
         "jobUrl": f"https://jobs.ashbyhq.com/t-alpha/{job_id}", "applyUrl": f"https://jobs.ashbyhq.com/t-alpha/{job_id}/application",
         "descriptionHtml": f"<h2>What you'll do</h2><p>{description}</p>"}
    if published:
        posting["publishedAt"] = published
    return posting


JOB1 = job("j1", "Software Engineer, Reconciliation", "Reconcile card settlements from our Kafka event stream.")
JOB2 = job("j2", "Backend Engineer (Remote)", "Build payout services.", city="Remote, UK", workplace="Remote", published=None)
JOB_US = job("j3", "Account Executive", "Sell in New York.", country="United States", city="New York")


class Net:
    """Mutable fake internet: tests change responses between refreshes."""

    def __init__(self):
        self.routes = {
            "https://feed-a.test/feed/": (200, FEED_A),
            "https://feed-b.test/feed/": (200, FEED_B),
            "https://api.ashbyhq.com/posting-api/job-board/t-alpha": (200, json.dumps({"jobs": [JOB1, JOB2, JOB_US]})),
        }
        self.calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url).split("?")[0]
        self.calls.append(url)
        if url not in self.routes:
            return httpx.Response(404, text="not found")
        status, body = self.routes[url]
        return httpx.Response(status, text=body)

    def client(self) -> httpx.Client:
        return make_client(transport=httpx.MockTransport(self.handler))


def _wipe():
    with session() as db:
        db.execute(text("DELETE FROM passages WHERE vacancy_id IN (SELECT id FROM vacancies WHERE dataset_id = :d)"), {"d": DATASET})
        db.execute(text("UPDATE vacancies SET current_revision_id = NULL WHERE dataset_id = :d"), {"d": DATASET})
        db.execute(text("DELETE FROM vacancy_revisions WHERE vacancy_id IN (SELECT id FROM vacancies WHERE dataset_id = :d)"), {"d": DATASET})
        for table in ["vacancies", "announcements", "funding_events", "review_items", "fetch_runs", "snapshots", "companies"]:
            db.execute(text(f"DELETE FROM {table} WHERE dataset_id = :d"), {"d": DATASET})
        db.execute(text("DELETE FROM datasets WHERE id = :d"), {"d": DATASET})


@pytest.fixture()
def live(tmp_path):
    try:
        with engine().connect() as conn:
            conn.execute(text("SELECT 1 FROM fetch_runs LIMIT 1"))
    except Exception as e:  # pragma: no cover
        pytest.skip(f"database not migrated: {e}")
    (tmp_path / "sources.json").write_text(json.dumps(SOURCES))
    (tmp_path / "companies.json").write_text(json.dumps(COMPANIES))
    _wipe()
    net = Net()

    def run(at: datetime):
        with net.client() as client:
            return refresh(client, dataset=DATASET, base=tmp_path, now=at, fetch_kw=NO_WAIT)

    yield net, run
    _wipe()


def rows(sql: str, **params):
    with session() as db:
        return db.execute(text(sql), {"d": DATASET, **params}).mappings().all()


def vacancy_row(vacancy_id: str) -> dict:
    return dict(rows("SELECT * FROM vacancies WHERE id = :v", v=vacancy_id)[0])


def test_first_refresh_resolves_merges_and_scopes(live):
    net, run = live
    summary = run(START)
    assert summary["feeds"]["feed_a"] == {"status": "ok", "items": 4, "matched": 1, "review": 2, "not_a_round": 1}
    # two posts about the same Alphaledger round become one event; the later one corroborates it
    events = rows("SELECT * FROM funding_events WHERE dataset_id = :d")
    assert len(events) == 1 and str(events[0]["announced_on"]) == "2026-11-16"
    assert events[0]["stage"] == "Series A" and events[0]["amount_text"] == "£5m"
    assert [source["url"] for source in events[0]["corroborating"]] == ["https://feed-b.test/alpha"]
    # uncertain companies wait for a person; the unverified board is never polled
    review = {(item["kind"], item["subject_key"]) for item in rows("SELECT * FROM review_items WHERE dataset_id = :d AND status = 'open'")}
    assert review == {("unknown_company", "gammacorp"), ("unverified_board", "t_beta")}
    assert not any("t-beta" in url for url in net.calls)
    # the US-only job is out of scope; the remote UK job has no publication date
    vacancies = {row["id"]: row for row in rows("SELECT * FROM vacancies WHERE dataset_id = :d")}
    assert set(vacancies) == {"live_ashby_t-alpha_j1", "live_ashby_t-alpha_j2"}
    assert vacancies["live_ashby_t-alpha_j2"]["published_at"] is None
    assert vacancies["live_ashby_t-alpha_j2"]["published_at_reliable"] is False
    assert vacancies["live_ashby_t-alpha_j1"]["published_at_reliable"] is True
    assert vacancies["live_ashby_t-alpha_j2"]["workplace_type"] == "remote" and vacancies["live_ashby_t-alpha_j2"]["country"] == "GB"
    # searchable, on the current-time clock
    response = search("reconcile card settlements from Kafka", dataset=DATASET, mode="bm25")
    assert response["clock"] == "current time"
    assert response["results"][0]["vacancy_id"] == "live_ashby_t-alpha_j1"
    assert "Kafka event stream" in response["results"][0]["excerpts"][0]["text"]


def test_rerun_is_idempotent(live):
    _, run = live
    run(START)
    revision_count = rows("SELECT count(*) AS n FROM vacancy_revisions r JOIN vacancies v ON v.id = r.vacancy_id WHERE v.dataset_id = :d")[0]["n"]
    summary = run(START + timedelta(hours=6))
    assert summary["published"]["vacancies_reindexed"] == []
    assert summary["published"]["passages_embedded"] == 0
    assert rows("SELECT count(*) AS n FROM funding_events WHERE dataset_id = :d")[0]["n"] == 1
    assert rows("SELECT count(*) AS n FROM vacancy_revisions r JOIN vacancies v ON v.id = r.vacancy_id WHERE v.dataset_id = :d")[0]["n"] == revision_count
    vacancy = vacancy_row("live_ashby_t-alpha_j1")
    assert vacancy["first_seen_at"] == START and vacancy["last_seen_at"] == START + timedelta(hours=6)


def test_updated_posting_gets_a_new_revision(live):
    net, run = live
    run(START)
    changed = job("j1", "Software Engineer, Reconciliation", "Reconcile card settlements and own the ledger's SLOs.")
    net.routes["https://api.ashbyhq.com/posting-api/job-board/t-alpha"] = (200, json.dumps({"jobs": [changed, JOB2]}))
    summary = run(START + timedelta(days=1))
    assert summary["published"]["vacancies_reindexed"] == ["live_ashby_t-alpha_j1"]
    response = search("ledger SLOs", dataset=DATASET, mode="bm25")
    texts = [excerpt["text"] for card in response["results"] for excerpt in card["excerpts"]]
    assert any("SLOs" in quote for quote in texts) and not any("Kafka" in quote for quote in texts)  # old text is gone


def test_failed_board_read_keeps_roles_open(live):
    net, run = live
    run(START)
    net.routes["https://api.ashbyhq.com/posting-api/job-board/t-alpha"] = (503, "unavailable")
    summary = run(START + timedelta(days=1))
    assert summary["boards"]["t-alpha"]["status"] == "failed"
    assert summary["boards"]["t-alpha"]["kept_after_failure"] == 2
    runs = rows("SELECT * FROM fetch_runs WHERE dataset_id = :d AND source_key = 'ashby:t-alpha' ORDER BY id")
    assert runs[-1]["status"] == "failed" and runs[-1]["attempts"] == 3 and runs[-1]["http_status"] == 503
    vacancy = vacancy_row("live_ashby_t-alpha_j1")
    assert vacancy["status"] == "open" and vacancy["last_seen_at"] == START   # no new observation, nothing closed


def test_malformed_board_response_is_not_a_complete_read(live):
    net, run = live
    run(START)
    net.routes["https://api.ashbyhq.com/posting-api/job-board/t-alpha"] = (200, json.dumps({"error": "maintenance"}))
    summary = run(START + timedelta(days=1))
    assert summary["boards"]["t-alpha"]["status"] == "failed"
    assert vacancy_row("live_ashby_t-alpha_j2")["status"] == "open"


def test_complete_read_closes_missing_roles_and_reopens(live):
    net, run = live
    run(START)
    url = "https://api.ashbyhq.com/posting-api/job-board/t-alpha"
    net.routes[url] = (200, json.dumps({"jobs": [JOB1]}))
    summary = run(START + timedelta(days=1))
    assert summary["boards"]["t-alpha"]["closed"] == 1
    vacancy = vacancy_row("live_ashby_t-alpha_j2")
    assert vacancy["status"] == "closed" and vacancy["last_seen_at"] == START
    response = search("payout services", dataset=DATASET, mode="bm25")
    assert "live_ashby_t-alpha_j2" not in {card["vacancy_id"] for card in response["results"]}
    net.routes[url] = (200, json.dumps({"jobs": [JOB1, JOB2]}))
    summary = run(START + timedelta(days=2))
    assert summary["boards"]["t-alpha"]["reopened"] == 1 and vacancy_row("live_ashby_t-alpha_j2")["status"] == "open"


def test_feed_failure_keeps_earlier_announcements(live):
    net, run = live
    run(START)
    net.routes["https://feed-a.test/feed/"] = (500, "boom")
    net.routes["https://feed-b.test/feed/"] = (200, "<rss><channel><item>broken")
    summary = run(START + timedelta(days=1))
    assert summary["feeds"]["feed_a"]["status"] == "failed" and summary["feeds"]["feed_b"]["error"].startswith("parse")
    assert rows("SELECT count(*) AS n FROM funding_events WHERE dataset_id = :d")[0]["n"] == 1
    assert vacancy_row("live_ashby_t-alpha_j1")["last_seen_at"] == START + timedelta(days=1)  # boards still polled


def test_provider_date_after_first_observation_is_not_trusted(live):
    net, run = live
    run(START)
    republished = job("j1", "Software Engineer, Reconciliation", "Reconcile card settlements from our Kafka event stream.",
                      published="2026-12-03T10:00:00Z")
    net.routes["https://api.ashbyhq.com/posting-api/job-board/t-alpha"] = (200, json.dumps({"jobs": [republished, JOB2]}))
    run(START + timedelta(days=3))
    vacancy = vacancy_row("live_ashby_t-alpha_j1")
    assert vacancy["first_seen_at"] == START and vacancy["published_at_reliable"] is False


def test_demo_is_untouched_by_live_data(live):
    _, run = live
    before = search("Software Engineer reconciliation Kafka", dataset="demo", mode="bm25")
    run(START)
    after = search("Software Engineer reconciliation Kafka", dataset="demo", mode="bm25")
    assert [card["vacancy_id"] for card in after["results"]] == [card["vacancy_id"] for card in before["results"]]
    assert not any(card["vacancy_id"].startswith("live_") for card in after["results"])
    assert after["clock"] == "fixed demo snapshot date"


def test_fetch_retries_then_succeeds_and_honours_retry_after():
    responses = iter([httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(502), httpx.Response(200, text="ok")])
    waits: list[float] = []
    with make_client(transport=httpx.MockTransport(lambda request: next(responses))) as client:
        result = fetch(client, "https://x.test/", attempts=3, backoff=0.0, sleep=waits.append)
    assert result.ok and result.attempts == 3 and result.body == "ok"
    assert waits[0] == 2.0


def test_fetch_does_not_retry_404():
    calls = []
    with make_client(transport=httpx.MockTransport(lambda request: calls.append(1) or httpx.Response(404))) as client:
        result = fetch(client, "https://x.test/", attempts=3, sleep=lambda seconds: None)
    assert not result.ok and result.attempts == 1 and len(calls) == 1


@pytest.mark.parametrize("title,expected", [
    ("Italy’s Suprema raises €25 million to lead", (True, "Suprema", "€25 million", None)),
    ("SE3 raises $30M Series A to build", (True, "SE3", "$30M", "Series A")),
    ("London-based Acme secures £2m seed round", (True, "Acme", "£2m", "Seed")),
    ("Unit1 Studio breaks major barrier to avatar concert adoption, secures new investment", (True, None, None, None)),
    ("Introducing the Founders Council", (False, None, None, None)),
])
def test_parse_title(title, expected):
    assert parse_title(title) == expected
