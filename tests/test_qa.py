import pytest

from app.answering import ExtractiveAnswerer, LlmAnswerer
from app.documents import submit
from app.qa import ask
from app.retrieval import get_retriever
from conftest import drain, load_samples


@pytest.fixture
def indexed(conn, settings):
    load_samples(conn, settings)
    return conn


def run(conn, settings, question, answerer=None):
    return ask(conn, get_retriever("fts"), answerer or ExtractiveAnswerer(), question,
               settings.support_threshold, settings.top_k)


@pytest.mark.parametrize("question,document,location,expected", [
    ("How long must a password be?", "password-and-mfa-policy.pdf", "Page 1 · §2.1", "14 characters"),
    ("Do I need MFA to access the finance system?", "password-and-mfa-policy.pdf", "Page 1 · §3.1", "finance system"),
    ("How many days a week can I work from home?", "remote-work-and-vpn-policy.pdf", "Page 1 · §1.1", "3 days per week"),
    ("What do I do if my laptop is stolen?", "remote-work-and-vpn-policy.pdf", "Page 1 · §3.1", "within 2 hours"),
    ("How long are backups kept?", "data-retention-policy.pdf", "Page 1 · §2.3", "35 days"),
    ("What is our policy on using personal USB drives?", "device-and-laptop-policy.md", "Line 14 · 3. Removable media", "blocked by default"),
    ("How quickly must a P1 incident get a first response?", "incident-response-procedure.md", "Line 8 · table row · 1. Severity levels", "15 minutes"),
    ("Who owns the incident response procedure?", "incident-response-procedure.md", "Line 3 · document details", "Security"),
    ("How often are laptops replaced?", "device-and-laptop-policy.md", "Line 6 · 1. Company laptops", "4 years"),
])
def test_sample_questions_are_answered_with_the_right_source(indexed, settings, question, document, location, expected):
    r = run(indexed, settings, question)
    assert r["supported"], r["detail"]
    assert expected in r["answer"]
    top = r["passages"][0]
    assert (top["document"], top["location"]) == (document, location)


@pytest.mark.parametrize("question", [
    "What is the company's policy on parental leave?",
    "What is the dress code?",
    "What is the weather today?",
    "Can I work from Bali?",
    "?!",
])
def test_unsupported_questions_are_refused(indexed, settings, question):
    r = run(indexed, settings, question)
    assert not r["supported"] and r["answer"] is None
    assert all(p["role"] == "nearest" for p in r["passages"])


def test_usb_answer_shows_the_exception_as_context(indexed, settings):
    r = run(indexed, settings, "What is our policy on using personal USB drives?")
    context = [p for p in r["passages"] if p["role"] == "context"]
    assert context and "30 days" in context[0]["text"]


def test_replaced_document_answers_with_new_content_only(conn, settings):
    submit(conn, settings, "leave.md", b"# Leave\n\nStaff get 20 days of annual leave.\n")
    drain(conn, settings)
    assert "20 days" in run(conn, settings, "How much annual leave do staff get?")["answer"]
    submit(conn, settings, "leave.md", b"# Leave\n\nStaff get 25 days of annual leave.\n")
    drain(conn, settings)
    r = run(conn, settings, "How much annual leave do staff get?")
    assert "25 days" in r["answer"]
    assert not any("20 days" in p["text"] for p in r["passages"])


def test_documents_that_disagree_are_flagged(conn, settings):
    submit(conn, settings, "a.md", b"# A\n\nA stolen laptop must be reported within 2 hours.\n")
    submit(conn, settings, "b.md", b"# B\n\nA stolen laptop must be reported within 1 hour.\n")
    drain(conn, settings)
    r = run(conn, settings, "When must a stolen laptop be reported?")
    assert r["supported"] and r["sources_differ"]


def test_tampered_passage_fails_the_quote_check(indexed, settings):
    indexed.execute("UPDATE passages SET text = 'Backups are retained for 999 days.' WHERE text LIKE '%Backups are retained%'")
    r = run(indexed, settings, "How long are backups kept?")
    assert "999" not in (r["answer"] or "")


def test_llm_answer_with_invented_quote_falls_back(indexed, settings, monkeypatch):
    from dataclasses import replace
    llm = LlmAnswerer(replace(settings, llm_endpoint="http://x", llm_api_key="k"))
    monkeypatch.setattr(llm, "_call", lambda prompt: '{"answer": "Forever.", "quotes": ["kept forever"]}')
    r = run(indexed, settings, "How long are backups kept?", llm)
    assert r["answer"] == "Backups are retained for 35 days."
    monkeypatch.setattr(llm, "_call", lambda prompt: '{"answer": "35 days.", "quotes": ["Backups are retained for 35 days."]}')
    assert run(indexed, settings, "How long are backups kept?", llm)["answer"] == "35 days."
