"""Job HTML -> plain text that keeps headings and source positions.

The output `text` is what we store as the revision's description. Every block records
its character span in that text so a passage can be quoted exactly as the source said it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup, NavigableString, Tag

_BLOCK_TAGS = ["h1", "h2", "h3", "h4", "h5", "h6", "p", "li"]
_WS = re.compile(r"\s+")


@dataclass
class Block:
    text: str
    start: int
    end: int
    is_heading: bool = False


@dataclass
class Section:
    heading: str | None
    index: int
    blocks: list[Block] = field(default_factory=list)


@dataclass
class NormalisedDoc:
    text: str
    sections: list[Section]


def _clean(text: str) -> str:
    return _WS.sub(" ", text).strip()


def _is_bold_only_paragraph(element: Tag) -> bool:
    """Greenhouse/Lever often write headings as <p><strong>Heading</strong></p>."""
    if element.name != "p":
        return False
    children = [child for child in element.children if not (isinstance(child, NavigableString) and not child.strip())]
    return (
        len(children) == 1
        and isinstance(children[0], Tag)
        and children[0].name in ("strong", "b")
        and len(_clean(children[0].get_text())) <= 80
    )


def normalise_html(html: str) -> NormalisedDoc:
    soup = BeautifulSoup(html, "html.parser")
    elements = [
        element
        for element in soup.find_all(_BLOCK_TAGS)
        # Skip blocks nested in another block (e.g. <p> inside <li>) to avoid duplicates.
        if not any(parent.name in _BLOCK_TAGS for parent in element.parents if isinstance(parent, Tag))
    ]
    if not elements:
        elements_text = [(_clean(soup.get_text(" ")), False)]
    else:
        elements_text = []
        for element in elements:
            heading = element.name.startswith("h") or _is_bold_only_paragraph(element)
            text = _clean(element.get_text(" "))
            if element.name == "li":
                text = f"- {text}"
            elements_text.append((text, heading))

    parts: list[str] = []
    sections: list[Section] = [Section(heading=None, index=0)]
    position = 0
    for text, heading in elements_text:
        if not text:
            continue
        if parts:
            parts.append("\n\n" if heading or not text.startswith("- ") else "\n")
            position += len(parts[-1])
        start, end = position, position + len(text)
        parts.append(text)
        position = end
        if heading:
            sections.append(Section(heading=text, index=len(sections)))
            sections[-1].blocks.append(Block(text, start, end, is_heading=True))
        else:
            sections[-1].blocks.append(Block(text, start, end))
    sections = [section for section in sections if any(not block.is_heading for block in section.blocks)]
    return NormalisedDoc(text="".join(parts), sections=sections)
