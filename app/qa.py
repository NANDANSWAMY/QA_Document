"""Question answering: retrieve, check support in code, then (only if supported) answer."""
from __future__ import annotations

import sqlite3
import time

from .answering import Answerer
from .grounding import Scored, conflicting_durations, score
from .retrieval import Retriever
from .text import stem, tokens

CANDIDATES = 25


def ask(conn: sqlite3.Connection, retriever: Retriever, answerer: Answerer, question: str,
        threshold: float, top_k: int) -> dict:
    started = time.perf_counter()
    question = " ".join(question.split())[:500]
    candidates = retriever.search(conn, question, CANDIDATES)
    full_texts = _full_texts(conn, {c.version_id for c in candidates})
    scored = score(conn, question, candidates, threshold, full_texts)
    evidence = [s for s in scored if s.supported][:top_k]

    if not evidence:
        terms = _words(question, scored[0].missing) if scored else []
        return {
            "question": question,
            "supported": False,
            "answer": None,
            "message": "The indexed documents don't answer this question, so no answer is given.",
            "detail": (f"Closest passage covers {int(scored[0].support * 100)}% of the question "
                       f"(needs {int(threshold * 100)}%). Not found: {', '.join(terms) or '-'}."
                       if scored else "No passage shares any key words with the question."),
            "passages": [_passage(s, "nearest") for s in scored[:2]],
            "sources_differ": None,
            "answerer": None,
            "elapsed_ms": _ms(started),
        }

    answer = answerer.answer(question, evidence)
    shown = [_passage(s, "evidence") for s in evidence]
    context = _next_in_section(conn, evidence[0], {s.candidate.passage_id for s in evidence})
    if context:
        shown.insert(1, context)
    return {
        "question": question,
        "supported": True,
        "answer": answer,
        "message": None,
        "detail": None,
        "passages": shown,
        "sources_differ": conflicting_durations(evidence),
        "answerer": answerer.name,
        "elapsed_ms": _ms(started),
    }


def _words(question: str, term_stems: list[str]) -> list[str]:
    """Show the user's own words rather than internal stems ('leave', not 'leav')."""
    by_stem: dict[str, str] = {}
    for t in tokens(question):
        by_stem.setdefault(stem(t), t)
    return [by_stem.get(s, s) for s in term_stems]


def _full_texts(conn: sqlite3.Connection, version_ids: set[int]) -> dict[int, str]:
    if not version_ids:
        return {}
    marks = ",".join("?" * len(version_ids))
    rows = conn.execute(f"SELECT id, full_text FROM versions WHERE id IN ({marks})", tuple(version_ids))
    return {r["id"]: r["full_text"] or "" for r in rows}


def _next_in_section(conn: sqlite3.Connection, top: Scored, exclude: set[int]) -> dict | None:
    """The passage right after the best one, when it sits under the same heading. It often
    holds the rest of the rule (an exception, the next step) and helps the reader judge."""
    c = top.candidate
    row = conn.execute(
        """SELECT id, text, location, heading FROM passages
           WHERE version_id = ? AND ord = ? AND heading = ?""",
        (c.version_id, c.ord + 1, c.heading)).fetchone()
    if not row or row["id"] in exclude:
        return None
    return {"document": c.document, "title": c.title, "doc_version": c.doc_version,
            "indexed_at": c.indexed_at, "location": row["location"], "heading": row["heading"],
            "text": row["text"], "support": None, "matched": [], "role": "context"}


def _passage(s: Scored, role: str) -> dict:
    c = s.candidate
    return {"document": c.document, "title": c.title, "doc_version": c.doc_version,
            "indexed_at": c.indexed_at, "location": c.location, "heading": c.heading, "text": c.text,
            "support": s.support, "matched": s.matched, "role": role}


def _ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)
