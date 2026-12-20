"""Company resolution and board verification.

Announcements name companies; job boards are keyed by provider slugs. The link between them comes
only from `data/live/companies.json`, a reviewed list. A mapping counts as verified when the
company's official site (its domain, or a careers page on it) links to that exact board; the
checked URL and time are kept as evidence. Anything else becomes a review item: a portfolio
announcement establishes neither a company's domain nor where it is based.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.live.http import fetch

LIVE_DIR = Path(__file__).resolve().parents[2] / "data" / "live"
CAREERS_PATHS = ["", "/careers", "/jobs", "/careers/", "/company/careers", "/about/careers"]


def norm(name: str) -> str:
    key = name.lower().replace("&", "and")
    key = re.sub(r"\b(ltd|limited|inc|plc|technologies|technology|labs|ai|hq|group)\b", " ", key)
    return re.sub(r"[^a-z0-9]", "", key)


def load_json(name: str, base: Path = LIVE_DIR) -> dict:
    return json.loads((base / name).read_text())


def index_companies(companies: list[dict]) -> dict[str, dict]:
    index = {}
    for company in companies:
        for name in [company["canonical_name"], *company.get("aliases", [])]:
            index[norm(name)] = company
    return index


def match(name: str | None, company_index: dict[str, dict]) -> dict | None:
    return company_index.get(norm(name)) if name else None


def verify_board(client: httpx.Client, domain: str, provider: str, board: str, careers_url: str | None = None,
                 **fetch_kw) -> dict:
    """Look for a link to the board on the official site. Returns {verified, evidence, tried}."""
    if provider != "ashby":
        raise ValueError("only Ashby boards are supported")
    needle = re.compile(rf"(?:jobs|api)\.ashbyhq\.com/(?:posting-api/job-board/)?{re.escape(board)}(?:[/\"'?#]|$)", re.I)
    urls = ([careers_url] if careers_url else []) + [f"https://{domain}{path}" for path in CAREERS_PATHS]
    tried = []
    for url in dict.fromkeys(urls):
        if not url.startswith(f"https://{domain}") and not url.startswith(f"https://www.{domain}"):
            tried.append({"url": url, "result": "skipped: not on the official domain"})
            continue
        page = fetch(client, url, attempts=2, **fetch_kw)
        if not page.ok:
            tried.append({"url": url, "result": page.error})
            continue
        if needle.search(page.body or ""):
            return {"verified": True, "tried": tried,
                    "evidence": [{"claim": f"{url} links to the {provider} board '{board}'", "source_url": url,
                                  "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}]}
        tried.append({"url": url, "result": "no link to the board"})
    return {"verified": False, "evidence": [], "tried": tried}
