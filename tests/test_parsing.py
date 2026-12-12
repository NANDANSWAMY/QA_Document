import pytest

from app.parsing import ParseError, normalise, parse
from conftest import sample


def test_pdf_clauses_keep_page_and_clause_number():
    doc = parse("remote-work-and-vpn-policy.pdf", sample("remote-work-and-vpn-policy.pdf"))
    assert doc.title == "Remote Work and VPN Policy"
    assert doc.doc_version == "3.0"
    clause = next(p for p in doc.passages if "2 hours" in p.text)
    assert clause.location == "Page 1 · §3.1"
    assert "Lost or stolen devices" in clause.heading
    # A sentence wrapped over two lines in the PDF comes back as one passage.
    assert any("Personal computers must not be used to access internal systems." in p.text
               for p in doc.passages)


def test_every_passage_appears_in_the_source_text():
    for name in ["password-and-mfa-policy.pdf", "data-retention-policy.pdf",
                 "device-and-laptop-policy.md", "incident-response-procedure.md"]:
        doc = parse(name, sample(name))
        for p in doc.passages:
            if "table row" in p.location:
                continue  # rows are rebuilt as "Column: value" pairs
            assert normalise(p.text) in doc.full_text, (name, p.text)


def test_markdown_table_rows_keep_their_column_names():
    doc = parse("incident-response-procedure.md", sample("incident-response-procedure.md"))
    row = next(p for p in doc.passages if "P1" in p.text and "Critical" in p.text)
    assert "First response: 15 minutes" in row.text
    assert row.line == 8
    assert "Severity levels" in row.location


def test_owner_and_version_line_is_a_searchable_passage():
    doc = parse("device-and-laptop-policy.md", sample("device-and-laptop-policy.md"))
    assert doc.doc_version == "2.0"
    meta = next(p for p in doc.passages if "Owner" in p.text)
    assert meta.text == "Owner: IT Operations | Version: 2.0"
    assert meta.location == "Line 3 · document details"


def test_long_paragraphs_are_split():
    text = "# Long\n\n" + " ".join(f"Sentence number {i} is here." for i in range(60))
    doc = parse("long.md", text.encode())
    assert len(doc.passages) > 1
    assert all(len(p.text.split()) <= 95 for p in doc.passages)


@pytest.mark.parametrize("name,data", [
    ("bad.pdf", b"not really a pdf"),
    ("notes.docx", b"hello"),
    ("binary.md", b"\xff\xfe\x00bad"),
])
def test_bad_files_raise_parse_error(name, data):
    with pytest.raises(ParseError):
        parse(name, data)
