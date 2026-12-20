"""Job HTML to text and passages (app/ingest/normalise.py, app/ingest/chunking.py)."""

from app.ingest.chunking import chunk_document
from app.ingest.normalise import normalise_html


def words(text: str) -> int:
    return len(text.split())


HTML = (
    "<h2>About us</h2><p>We are a company.</p>"
    "<p><strong>What you'll do</strong></p><ul><li>Reconcile transactions.</li><li>Own reliability.</li></ul>"
    "<h2>Benefits</h2><p>Holiday. " + "Lots of words here. " * 30 + "</p>"
)


def test_normalise_keeps_headings_and_exact_spans():
    doc = normalise_html(HTML)
    assert [section.heading for section in doc.sections] == ["About us", "What you'll do", "Benefits"]
    for section in doc.sections:
        for block in section.blocks:
            assert doc.text[block.start : block.end] == block.text
    assert "- Reconcile transactions." in doc.text


def test_short_description_stays_whole():
    doc = normalise_html("<p>Build ledgers.</p><p>Hybrid in Leeds.</p>")
    chunks = chunk_document(doc, "Engineer", words, 100)
    assert len(chunks) == 1 and chunks[0].original_text == doc.text
    assert chunks[0].indexed_text.startswith("Engineer\n")


def test_long_description_splits_by_section_with_contextual_header():
    doc = normalise_html(HTML)
    chunks = chunk_document(doc, "Ledger Engineer", words, 40)
    assert len(chunks) >= 3
    for chunk in chunks:
        assert doc.text[chunk.char_start : chunk.char_end] == chunk.original_text  # quotable span
        assert chunk.indexed_text.startswith("Ledger Engineer\n" + (chunk.section_heading or ""))
        assert chunk.token_count <= 40
    assert {chunk.section_heading for chunk in chunks} == {"About us", "What you'll do", "Benefits"}
