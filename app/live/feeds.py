"""Read investor RSS feeds into round announcements.

Only the headline is parsed for structure, because both selected feeds put the company first:
"Metaview raises $35M Series B to ...". Amounts and stages are kept as stated, never converted.
Items without a raise verb (firm news, hires, reports) are kept as `not_a_round`.
"""

from __future__ import annotations

import hashlib
import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from email.utils import parsedate_to_datetime

_NS = {"content": "http://purl.org/rss/1.0/modules/content/"}
_VERB = r"(?:raises|raised|secures|secured|closes|closed|lands|bags|announces)"
_NAME = re.compile(rf"^(?P<name>.+?)\s+{_VERB}\b", re.I)
_POSSESSIVE = re.compile(r"^[A-Z][\w.-]*(?:\s[A-Z][\w.-]*)?[’']s\s+")          # "Italy’s Suprema"
_DESCRIPTOR = re.compile(r"^(?:[A-Z][\w-]+[- ]based|UK|British|London)\s+", re.I)  # "London-based X"
_AMOUNT = re.compile(r"(?:[£$€]\s?\d[\d.,]*\s?(?:bn|billion|m|million|k)?\b|\d[\d.,]*\s?(?:bn|billion|m|million)\s?(?:pounds|dollars|euros)?)",
                     re.I)
_STAGE = re.compile(r"\b(pre-?seed|seed|series [a-f]\+?|growth round|bridge round)\b", re.I)


@dataclass
class Announcement:
    id: str
    source_key: str
    source_url: str
    title: str
    published_on: date
    raw_text: str
    company_name: str | None
    amount_text: str | None
    stage: str | None
    is_round: bool


def _plain(markup: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", markup or ""))).strip()


def parse_title(title: str) -> tuple[bool, str | None, str | None, str | None]:
    """Return (is a round, company name, amount as stated, stage as stated) from a headline.

    The name is None when the headline does not start with a short name (more than four
    words or a comma before the verb): that announcement goes to review rather than being guessed.
    """
    headline = _NAME.match(title.strip())
    if not headline:
        return False, None, None, None
    name = _DESCRIPTOR.sub("", _POSSESSIVE.sub("", headline.group("name").strip())).strip(" ,:–-")
    if not name or "," in name or len(name.split()) > 4:
        name = None
    amount = _AMOUNT.search(title)
    stage = _STAGE.search(title)
    stage_text = stage.group(1).title().replace("Pre-Seed", "Pre-seed").replace("Preseed", "Pre-seed") if stage else None
    return True, name, amount.group(0).strip() if amount else None, stage_text


def parse_feed(xml_text: str, source_key: str) -> list[Announcement]:
    root = ET.fromstring(xml_text)
    out = []
    for item in root.iter("item"):
        title = _plain(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        guid = (item.findtext("guid") or link).strip()
        pub = item.findtext("pubDate")
        if not title or not link or not pub:
            continue
        body = item.findtext("content:encoded", namespaces=_NS) or item.findtext("description") or ""
        is_round, name, amount, stage = parse_title(title)
        out.append(Announcement(
            id=f"{source_key}:{hashlib.sha256(guid.encode()).hexdigest()[:16]}",
            source_key=source_key, source_url=link, title=title,
            published_on=parsedate_to_datetime(pub).date(), raw_text=_plain(body) or title,
            company_name=name, amount_text=amount, stage=stage, is_round=is_round,
        ))
    return out
