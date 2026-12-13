"""Hybrid retrieval (DOCQA_RETRIEVER=hybrid) is entirely optional: these tests are skipped,
exactly like production, if sentence-transformers isn't installed."""
import pytest

pytest.importorskip("sentence_transformers")

from app import db
from app.documents import delete_document, submit
from app.retrieval import get_retriever
from app.worker import run_once

MD = b"""# Relocation Policy

## 3.2 Abroad assignments
Staff relocating abroad for a project must inform their line manager at least ten
working days ahead of departure.
"""


@pytest.fixture
def hybrid_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCQA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DOCQA_RETRIEVER", "hybrid")
    monkeypatch.setenv("DOCQA_LEASE_SECONDS", "1")
    monkeypatch.setenv("DOCQA_HEARTBEAT_SECONDS", "0.2")
    from app.config import load
    return load()


@pytest.fixture
def hybrid_conn(hybrid_settings):
    c = db.connect(hybrid_settings.db_path)
    db.init(c)
    yield c
    c.close()


def test_indexing_with_hybrid_retriever_stores_one_vector_per_passage(hybrid_conn, hybrid_settings):
    submit(hybrid_conn, hybrid_settings, "relocation.md", MD)
    while run_once(hybrid_conn, hybrid_settings, "w") is not None:
        pass
    passages = hybrid_conn.execute("SELECT count(*) FROM passages").fetchone()[0]
    vectors = hybrid_conn.execute("SELECT count(*) FROM passage_vectors").fetchone()[0]
    assert passages == vectors > 0


def test_hybrid_retriever_still_returns_something_when_bm25_finds_nothing(hybrid_conn, hybrid_settings):
    submit(hybrid_conn, hybrid_settings, "relocation.md", MD)
    while run_once(hybrid_conn, hybrid_settings, "w") is not None:
        pass
    retriever = get_retriever(hybrid_settings.retriever)
    bm25_only = retriever._fts.search(hybrid_conn, "duration of paid leave for a sick child", 25)
    hybrid = retriever.search(hybrid_conn, "duration of paid leave for a sick child", 25)
    assert bm25_only == []
    assert len(hybrid) == 1
    assert "relocating abroad" in hybrid[0].text


def test_deleting_a_document_removes_its_passage_vectors_too(hybrid_conn, hybrid_settings):
    submit(hybrid_conn, hybrid_settings, "relocation.md", MD)
    while run_once(hybrid_conn, hybrid_settings, "w") is not None:
        pass
    assert hybrid_conn.execute("SELECT count(*) FROM passage_vectors").fetchone()[0] == 1
    assert delete_document(hybrid_conn, "relocation.md") is True
    assert hybrid_conn.execute("SELECT count(*) FROM passage_vectors").fetchone()[0] == 0
