"""Retrievers find candidate passages. They are swappable behind one small interface.

The built-in FtsRetriever uses SQLite FTS5 (BM25 ranking, Porter stemming). It searches only
the live version of each document, so a replaced file can never leak into an answer.
To add another retriever (embeddings, Azure AI Search, ...), implement `search` and register
it in RETRIEVERS; nothing else changes because the support check runs on whatever comes back.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Protocol

from .text import ranking_words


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


RETRIEVERS: dict[str, type] = {"fts": FtsRetriever}


def get_retriever(name: str) -> Retriever:
    try:
        return RETRIEVERS[name]()
    except KeyError:
        raise ValueError(f"Unknown retriever '{name}'. Options: {', '.join(RETRIEVERS)}") from None
