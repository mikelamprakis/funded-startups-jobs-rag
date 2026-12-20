"""Structure-aware chunking.

Rules (documented in README):
1. If the whole description fits in `max_tokens`, keep it as one passage.
2. Otherwise split by section; within a section, pack consecutive paragraphs/list items
   up to `max_tokens`. A single block over the limit is split at sentence boundaries.
3. Every passage is a contiguous span of the normalised description, so the quoted
   `original_text` is exactly what the source said. The indexed text prepends the job
   title and section heading ("contextual header").
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Callable

from app.ingest.normalise import Block, NormalisedDoc

CHUNKER_VERSION = "sections-v1"
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\-•])")

TokenCounter = Callable[[str], int]


@dataclass
class Chunk:
    ordinal: int
    section_heading: str | None
    section_index: int
    char_start: int
    char_end: int
    original_text: str
    indexed_text: str
    token_count: int

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.indexed_text.encode()).hexdigest()


def chunker_revision(max_tokens: int) -> str:
    return f"{CHUNKER_VERSION}-max{max_tokens}"


def indexed_text(title: str, heading: str | None, original: str) -> str:
    header = title if not heading else f"{title}\n{heading}"
    return f"{header}\n{original}"


def _sentences(block: Block) -> list[Block]:
    """Split an over-long block into sentence spans; the packer below regroups them."""
    pieces: list[Block] = []
    offset = 0
    for sentence in _SENTENCE_END.split(block.text):
        idx = block.text.index(sentence, offset)
        offset = idx + len(sentence)
        pieces.append(Block(sentence, block.start + idx, block.start + offset))
    return pieces


def chunk_document(doc: NormalisedDoc, title: str, count: TokenCounter, max_tokens: int) -> list[Chunk]:
    def make(ordinal: int, heading: str | None, section_index: int, start: int, end: int) -> Chunk:
        original = doc.text[start:end]
        idx = indexed_text(title, heading, original)
        return Chunk(ordinal, heading, section_index, start, end, original, idx, count(idx))

    if not doc.text:
        return []
    if count(indexed_text(title, None, doc.text)) <= max_tokens:
        return [make(0, None, 0, 0, len(doc.text))]

    chunks: list[Chunk] = []
    for section in doc.sections:
        body = [block for block in section.blocks if not block.is_heading]
        expanded: list[Block] = []
        for block in body:
            expanded.extend(_sentences(block) if count(block.text) > max_tokens else [block])
        group: list[Block] = []
        for block in expanded:
            candidate = group + [block]
            span = doc.text[candidate[0].start : candidate[-1].end]
            if group and count(indexed_text(title, section.heading, span)) > max_tokens:
                chunks.append(make(len(chunks), section.heading, section.index, group[0].start, group[-1].end))
                group = [block]
            else:
                group = candidate
        if group:
            chunks.append(make(len(chunks), section.heading, section.index, group[0].start, group[-1].end))
    return chunks
