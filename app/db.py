"""SQLite storage. One file holds documents, versions, the job queue and the search index.

SQLite in WAL mode lets the API read while the worker writes, and every state change that
matters (passages in, old version out, job done) happens in a single transaction, so a crash
at any point leaves either the old state or the new one, never a mix.
"""
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id                 INTEGER PRIMARY KEY,
    name               TEXT NOT NULL UNIQUE,      -- file name, lower case: the document's identity
    display_name       TEXT NOT NULL,
    current_version_id INTEGER,                   -- the version that answers questions
    created_at         REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS versions (
    id            INTEGER PRIMARY KEY,
    document_id   INTEGER NOT NULL REFERENCES documents(id),
    sha256        TEXT NOT NULL,
    size          INTEGER NOT NULL,
    status        TEXT NOT NULL,                  -- queued | indexing | ready | superseded | failed
    error         TEXT,
    title         TEXT,
    doc_version   TEXT,                           -- version the document states about itself
    full_text     TEXT,                           -- normalised, for verifying quotes
    passage_count INTEGER,
    uploaded_at   REAL NOT NULL,
    indexed_at    REAL,
    updated_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS versions_sha ON versions(sha256);
CREATE INDEX IF NOT EXISTS versions_doc ON versions(document_id);

CREATE TABLE IF NOT EXISTS jobs (
    id          INTEGER PRIMARY KEY,
    version_id  INTEGER NOT NULL UNIQUE REFERENCES versions(id),
    state       TEXT NOT NULL,                    -- pending | running | done | failed
    attempts    INTEGER NOT NULL DEFAULT 0,
    worker      TEXT,
    lease_until REAL,
    last_error  TEXT,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_claim ON jobs(state, lease_until);

CREATE TABLE IF NOT EXISTS passages (
    id         INTEGER PRIMARY KEY,
    version_id INTEGER NOT NULL REFERENCES versions(id),
    ord        INTEGER NOT NULL,
    text       TEXT NOT NULL,
    location   TEXT NOT NULL,
    heading    TEXT NOT NULL,
    page       INTEGER,
    line       INTEGER
);
CREATE INDEX IF NOT EXISTS passages_version ON passages(version_id);

-- rowid of a row here is the id of its passage
CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts
    USING fts5(text, heading, tokenize = 'porter unicode61');

-- Only populated when DOCQA_RETRIEVER=hybrid. A 384-dim float32 vector, raw bytes.
CREATE TABLE IF NOT EXISTS passage_vectors (
    passage_id INTEGER PRIMARY KEY REFERENCES passages(id),
    vector     BLOB NOT NULL
);
"""


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


@contextmanager
def transaction(conn: sqlite3.Connection):
    """BEGIN IMMEDIATE takes the write lock up front so two writers never interleave."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def now() -> float:
    return time.time()
