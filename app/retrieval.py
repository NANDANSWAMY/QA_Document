"""Retrievers find candidate passages. They are swappable behind one small interface.

The built-in FtsRetriever uses SQLite FTS5 (BM25 ranking, Porter stemming). It searches only
the live version of each document, so a replaced file can never leak into an answer.
To add another retriever (embeddings, Azure AI Search, ...), implement `search` and register
it in RETRIEVERS; nothing else changes because the support check runs on whatever comes back.

HybridRetriever (DOCQA_RETRIEVER=hybrid, needs `pip install -r requirements-embeddings.txt`)
adds a local embedding model purely to improve *recall* - finding passages BM25 misses because
they paraphrase the question instead of sharing its words. It never changes what counts as
*supported*: grounding still scores every candidate on literal, IDF-weighted term overlap,
whichever retriever found it. See NOTES.md for why that separation matters.
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from typing import Protocol

from .text import ranking_words

log = logging.getLogger("docqa.retrieval")


@dataclass
class Candidate:
    passage_id: int
    version_id: int
    document: str
    title: str
    doc_version: str | None
    indexed_at: float
    text: str
    location: str
    heading: str
    ord: int
    rank: float  # retriever's own score; lower is better for BM25


class Retriever(Protocol):
    def search(self, conn: sqlite3.Connection, question: str, limit: int) -> list[Candidate]: ...


class FtsRetriever:
    def search(self, conn: sqlite3.Connection, question: str, limit: int) -> list[Candidate]:
        words = ranking_words(question)
        if not words:
            return []
        match = " OR ".join(f'"{w}"' for w in words)
        rows = conn.execute(
            """SELECT p.id, p.version_id, p.text, p.location, p.heading, p.ord,
                      d.display_name, v.title, v.doc_version, v.indexed_at,
                      bm25(passages_fts, 1.0, 0.4) AS rank
               FROM passages_fts
               JOIN passages p ON p.id = passages_fts.rowid
               JOIN versions v ON v.id = p.version_id
               JOIN documents d ON d.current_version_id = v.id
               WHERE passages_fts MATCH ?
               ORDER BY rank LIMIT ?""", (match, limit)).fetchall()
        return [Candidate(r["id"], r["version_id"], r["display_name"], r["title"] or r["display_name"],
                          r["doc_version"], r["indexed_at"], r["text"], r["location"], r["heading"],
                          r["ord"], r["rank"]) for r in rows]


class HybridRetriever:
    """BM25 candidates plus whatever a local embedding model finds that BM25 missed.

    Needs passages indexed while DOCQA_RETRIEVER=hybrid was set, so passage_vectors has rows
    (the worker computes them once, at indexing time - see worker.py). A document indexed
    only under DOCQA_RETRIEVER=fts simply contributes no embedding candidates; BM25 alone
    still covers it.

    The model needs sentence-transformers installed and, the first time it runs anywhere,
    a one-time download of its weights - this is the one optional path in the whole project
    that can need the internet. If either isn't available (not installed, or no network and
    no cached weights), this degrades to plain BM25 rather than failing the whole app: the
    brief's "must work without ... internet access" promise is about the default path, and
    this makes sure turning the optional one on and having it fail can't take that down too.
    """

    def __init__(self):
        self._fts = FtsRetriever()
        self._ready = False
        try:
            from . import embeddings
            embeddings._get_model()  # pay the one-time load cost at startup, not on first question
            self._ready = True
        except Exception as exc:
            log.warning("hybrid retrieval unavailable (%s); falling back to BM25 only", exc)

    def search(self, conn: sqlite3.Connection, question: str, limit: int) -> list[Candidate]:
        bm25 = self._fts.search(conn, question, limit)
        if not self._ready:
            return bm25
        from . import embeddings
        import numpy as np

        have = {c.passage_id for c in bm25}
        room = limit - len(bm25)
        if room <= 0:
            return bm25

        where = ""
        params: tuple = ()
        if have:  # NOT IN (NULL) would match nothing at all, so only add this when non-empty
            where = f"WHERE pv.passage_id NOT IN ({','.join('?' * len(have))})"
            params = tuple(have)
        rows = conn.execute(
            f"""SELECT pv.passage_id, pv.vector, p.version_id, p.text, p.location, p.heading, p.ord,
                       d.display_name, v.title, v.doc_version, v.indexed_at
                FROM passage_vectors pv
                JOIN passages p ON p.id = pv.passage_id
                JOIN versions v ON v.id = p.version_id
                JOIN documents d ON d.current_version_id = v.id
                {where}""",
            params).fetchall()
        if not rows:
            return bm25

        qvec = embeddings.embed([question])[0]
        scored = sorted(
            ((float(np.dot(qvec, embeddings.from_blob(r["vector"]))), r) for r in rows),
            key=lambda x: -x[0])[:room]
        extra = [Candidate(r["passage_id"], r["version_id"], r["display_name"],
                           r["title"] or r["display_name"], r["doc_version"], r["indexed_at"],
                           r["text"], r["location"], r["heading"], r["ord"], rank=-sim)
                 for sim, r in scored]
        return bm25 + extra


RETRIEVERS: dict[str, type] = {"fts": FtsRetriever, "hybrid": HybridRetriever}


def get_retriever(name: str) -> Retriever:
    try:
        return RETRIEVERS[name]()
    except KeyError:
        raise ValueError(f"Unknown retriever '{name}'. Options: {', '.join(RETRIEVERS)}") from None
