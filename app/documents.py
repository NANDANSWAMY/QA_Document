"""Accepting uploads: deduplication, new versions and the job that indexes them.

Rules:
* The same bytes uploaded again (under any name) are a duplicate: nothing new is created.
* Different bytes under an existing file name are a new version of that document. The old
  version keeps answering questions until the new one is fully indexed, then it is swapped
  out in one transaction, so there is never a moment with both or neither.
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import db
from .config import Settings

ALLOWED = (".pdf", ".md", ".markdown", ".txt")


class UploadError(ValueError):
    pass


@dataclass
class UploadResult:
    document: str
    version_id: int
    status: str
    outcome: str  # "queued" | "duplicate" | "new_version" | "retry"


def clean_name(filename: str) -> str:
    name = os.path.basename((filename or "").replace("\\", "/")).strip()
    name = re.sub(r"[^\w.\- ()]", "_", name)
    if not name or name.startswith("."):
        raise UploadError("A file name is required")
    if not name.lower().endswith(ALLOWED):
        raise UploadError("Only .pdf, .md and .txt files are supported")
    return name


def store_file(settings: Settings, data: bytes) -> str:
    """Content-addressed storage: the file name is its hash, written atomically."""
    sha = hashlib.sha256(data).hexdigest()
    settings.files_dir.mkdir(parents=True, exist_ok=True)
    path = settings.files_dir / sha
    if not path.exists():
        tmp = path.with_suffix(f".tmp{os.getpid()}")
        tmp.write_bytes(data)
        os.replace(tmp, path)
    return sha


def file_path(settings: Settings, sha: str) -> Path:
    return settings.files_dir / sha


def submit(conn: sqlite3.Connection, settings: Settings, filename: str, data: bytes) -> UploadResult:
    display = clean_name(filename)
    if not data:
        raise UploadError("The file is empty")
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise UploadError(f"The file is larger than {settings.max_upload_mb} MB")

    sha = store_file(settings, data)
    key = display.lower()
    t = db.now()

    with db.transaction(conn):
        # Same content already live or on its way, under any name: nothing to do.
        same = conn.execute(
            """SELECT v.id, v.status, d.display_name FROM versions v JOIN documents d ON d.id = v.document_id
               WHERE v.sha256 = ? AND v.status IN ('queued', 'indexing', 'ready')
               ORDER BY v.id DESC LIMIT 1""", (sha,)).fetchone()
        if same:
            return UploadResult(same["display_name"], same["id"], same["status"], "duplicate")

        doc = conn.execute("SELECT id FROM documents WHERE name = ?", (key,)).fetchone()
        if doc:
            doc_id = doc["id"]
            outcome = "new_version"
        else:
            doc_id = conn.execute(
                "INSERT INTO documents(name, display_name, created_at) VALUES (?, ?, ?)",
                (key, display, t)).lastrowid
            outcome = "queued"

        old = conn.execute(
            """SELECT id FROM versions WHERE document_id = ? AND sha256 = ? AND status = 'failed'
               ORDER BY id DESC LIMIT 1""", (doc_id, sha)).fetchone()
        if old:
            # The same content failed before: run that version again rather than adding a copy.
            # (Going back to an older, superseded file is a new version, so it wins the swap.)
            version_id = old["id"]
            conn.execute(
                "UPDATE versions SET status='queued', error=NULL, uploaded_at=?, updated_at=? WHERE id=?",
                (t, t, version_id))
            conn.execute(
                """UPDATE jobs SET state='pending', attempts=0, worker=NULL, lease_until=NULL,
                   last_error=NULL, updated_at=? WHERE version_id=?""", (t, version_id))
            outcome = "retry" if outcome == "queued" else outcome
        else:
            version_id = conn.execute(
                """INSERT INTO versions(document_id, sha256, size, status, uploaded_at, updated_at)
                   VALUES (?, ?, ?, 'queued', ?, ?)""", (doc_id, sha, len(data), t, t)).lastrowid
            conn.execute(
                "INSERT INTO jobs(version_id, state, created_at, updated_at) VALUES (?, 'pending', ?, ?)",
                (version_id, t, t))
        conn.execute("UPDATE documents SET display_name = ? WHERE id = ?", (display, doc_id))

    return UploadResult(display, version_id, "queued", outcome)


def delete_document(conn: sqlite3.Connection, name: str) -> bool:
    """Remove a document and every version of it, including any pending indexing job.
    Stored file blobs are left on disk (content-addressed, so harmless to keep) but are no
    longer referenced by anything. Returns False if no document has that name."""
    key = name.strip().lower()
    with db.transaction(conn):
        doc = conn.execute("SELECT id FROM documents WHERE name = ?", (key,)).fetchone()
        if not doc:
            return False
        doc_id = doc["id"]
        version_ids = [r["id"] for r in conn.execute(
            "SELECT id FROM versions WHERE document_id = ?", (doc_id,)).fetchall()]
        for vid in version_ids:
            conn.execute(
                "DELETE FROM passages_fts WHERE rowid IN (SELECT id FROM passages WHERE version_id=?)", (vid,))
            conn.execute(
                "DELETE FROM passage_vectors WHERE passage_id IN (SELECT id FROM passages WHERE version_id=?)",
                (vid,))
            conn.execute("DELETE FROM passages WHERE version_id=?", (vid,))
            conn.execute("DELETE FROM jobs WHERE version_id=?", (vid,))
        conn.execute("UPDATE documents SET current_version_id=NULL WHERE id=?", (doc_id,))
        conn.execute("DELETE FROM versions WHERE document_id=?", (doc_id,))
        conn.execute("DELETE FROM documents WHERE id=?", (doc_id,))
    return True


def list_documents(conn: sqlite3.Connection) -> list[dict]:
    """Each document with its live version and, if different, the version being indexed."""
    docs = conn.execute("SELECT * FROM documents ORDER BY display_name COLLATE NOCASE").fetchall()
    out = []
    for d in docs:
        versions = conn.execute(
            """SELECT id, status, error, title, doc_version, passage_count, uploaded_at, indexed_at, sha256
               FROM versions WHERE document_id = ? ORDER BY id DESC""", (d["id"],)).fetchall()
        current = next((v for v in versions if v["id"] == d["current_version_id"]), None)
        pending = next((v for v in versions if v["status"] in ("queued", "indexing", "failed")
                        and (current is None or v["id"] > current["id"])), None)
        out.append({
            "name": d["display_name"],
            "current": _version(current),
            "pending": _version(pending),
            "status": (pending or current or {"status": "unknown"})["status"],
            "versions": len(versions),
        })
    return out


def _version(v) -> dict | None:
    if v is None:
        return None
    return {
        "id": v["id"], "status": v["status"], "error": v["error"], "title": v["title"],
        "doc_version": v["doc_version"], "passages": v["passage_count"],
        "uploaded_at": v["uploaded_at"], "indexed_at": v["indexed_at"], "sha256": v["sha256"][:12],
    }
