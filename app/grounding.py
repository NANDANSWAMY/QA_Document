"""Deciding, in code, whether the documents support an answer. No model is involved.

A passage supports an answer when:
  1. it covers enough of the question: the share of the question's key terms it contains,
     each term weighted by how rare it is across all passages (IDF), is at least the threshold.
     Rare words like "parental" or "P1" decide; common ones like "policy" barely count.
  2. it matches at least one specific (non-generic) term in its own text, not just its heading;
  3. its text really exists in the stored source of its document version (quote check).

If no passage passes, the answer is "not found", and the closest passages are shown as such.
"""
from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass

from .parsing import normalise
from .retrieval import Candidate
from .text import GENERIC_STEMS, forms, query_terms, stems

DURATION = re.compile(
    r"\b(\d+)\s+(business\s+days?|minutes?|hours?|days?|weeks?|months?|years?|characters?)\b", re.I)


@dataclass
class Scored:
    candidate: Candidate
    support: float
    matched: list[str]
    missing: list[str]
    verified: bool
    supported: bool = False


class TermStats:
    """Document frequency of each term among live passages, read from the FTS index."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.total = conn.execute(
            """SELECT count(*) FROM passages p JOIN documents d ON d.current_version_id = p.version_id"""
        ).fetchone()[0]
        self._cache: dict[str, int] = {}

    def idf(self, term: str) -> float:
        if term not in self._cache:
            words = " OR ".join(f'"{f}"' for f in sorted(forms(term)))
            try:
                self._cache[term] = self.conn.execute(
                    """SELECT count(*) FROM passages_fts JOIN passages p ON p.id = passages_fts.rowid
                       JOIN documents d ON d.current_version_id = p.version_id
                       WHERE passages_fts MATCH ?""", (words,)).fetchone()[0]
            except sqlite3.OperationalError:
                self._cache[term] = 0
        df = self._cache[term]
        return math.log((self.total + 1) / (df + 0.5)) + 0.1


def score(conn: sqlite3.Connection, question: str, candidates: list[Candidate],
          threshold: float, full_texts: dict[int, str]) -> list[Scored]:
    terms = query_terms(question)
    if not terms:
        return [Scored(c, 0.0, [], [], False) for c in candidates]
    stats = TermStats(conn)
    weights = {t: stats.idf(t) * (0.25 if t in GENERIC_STEMS else 1.0) for t in terms}
    total = sum(weights.values())

    out = []
    for c in candidates:
        body = stems(c.text)
        context = body | stems(c.heading)
        matched = [t for t in terms if forms(t) & context]
        specific_in_body = any(forms(t) & body for t in terms if t not in GENERIC_STEMS)
        support = sum(weights[t] for t in matched) / total
        verified = verify_quote(c.text, full_texts.get(c.version_id, ""))
        s = Scored(c, round(support, 3), matched, [t for t in terms if t not in matched], verified)
        s.supported = support >= threshold and specific_in_body and verified
        out.append(s)
    # Best support first; the retriever's rank breaks ties.
    out.sort(key=lambda s: (-s.support, s.candidate.rank))
    return out


def verify_quote(text: str, full_text: str) -> bool:
    """The passage must exist in the source. Table rows were rebuilt as 'Column: value'
    pairs, so for those every cell value must exist in the source instead."""
    if not full_text:
        return False
    if normalise(text) in full_text:
        return True
    if " | " in text or ": " in text:
        values = [part.split(": ", 1)[-1] for part in text.split(" | ")]
        return all(normalise(v) in full_text for v in values if v.strip())
    return False


def conflicting_durations(passages: list[Scored]) -> list[str] | None:
    """If supported passages from different documents state different time limits for the
    same thing, say so instead of silently picking one."""
    by_doc: dict[str, set[str]] = {}
    for s in passages:
        found = {f"{n} {u.lower()}" for n, u in DURATION.findall(s.candidate.text)}
        if found:
            by_doc.setdefault(s.candidate.document, set()).update(found)
    if len(by_doc) < 2:
        return None
    values = [v for vals in by_doc.values() for v in vals]
    if len(set(values)) < 2:
        return None
    return [f"{doc}: {', '.join(sorted(v))}" for doc, v in by_doc.items()]
