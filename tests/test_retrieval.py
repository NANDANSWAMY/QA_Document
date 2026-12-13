"""HybridRetriever must never take the whole app down. If the embedding model can't load
(not installed, or no network and no cached weights - exactly what a brief ground rule asks
for: the system must work without internet access the grader doesn't already have), it has
to fall back to plain BM25 instead of raising out of FastAPI's startup. This runs unconditionally
(no importorskip): it monkeypatches the load call, so it holds whether or not
sentence-transformers is actually installed."""
from conftest import drain

from app.documents import submit
from app.retrieval import HybridRetriever


def test_hybrid_retriever_degrades_to_bm25_when_the_model_is_unavailable(conn, settings, monkeypatch):
    import app.embeddings as embeddings

    def boom():
        raise RuntimeError("no network, no cached weights")

    monkeypatch.setattr(embeddings, "_get_model", boom)
    retriever = HybridRetriever()
    assert retriever._ready is False

    submit(conn, settings, "backups.md", b"# Backups\n\nBackups are kept for 35 days.")
    drain(conn, settings)
    candidates = retriever.search(conn, "how long are backups kept", 25)
    assert any("35 days" in c.text for c in candidates)
