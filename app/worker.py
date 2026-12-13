"""Background indexing worker.

Jobs live in the database, not in memory, so nothing is lost when a worker dies:

1. A worker claims a job by writing its id and a lease expiry onto it (one atomic UPDATE).
2. While it works, a heartbeat keeps pushing the lease forward.
3. If the worker crashes, the heartbeat stops, the lease runs out, and any worker (including
   the restarted one) claims the job again. Attempts are counted; after max_attempts the
   version is marked failed with the last error.
4. All results are written in one transaction that first checks the job still belongs to
   this worker. A half-finished index can never become visible.

Run several workers safely: `python -m app.worker` as many times as you like.
"""
from __future__ import annotations

import logging
import os
import signal
import socket
import sqlite3
import threading
import time
import uuid

from . import db
from .config import Settings, load
from .documents import file_path
from .parsing import ParseError, parse

log = logging.getLogger("docqa.worker")


class LostLease(Exception):
    """Another worker took the job over; our results must be thrown away."""


def claim(conn: sqlite3.Connection, settings: Settings, worker_id: str) -> sqlite3.Row | None:
    t = db.now()
    return conn.execute(
        """UPDATE jobs SET state='running', worker=?, lease_until=?, attempts=attempts+1, updated_at=?
           WHERE id = (SELECT id FROM jobs
                       WHERE state='pending' OR (state='running' AND lease_until < ?)
                       ORDER BY id LIMIT 1)
           RETURNING id, version_id, attempts, last_error""",
        (worker_id, t + settings.lease_seconds, t, t)).fetchone()


def _heartbeat(settings: Settings, job_id: int, worker_id: str, stop: threading.Event) -> None:
    conn = db.connect(settings.db_path)
    try:
        while not stop.wait(settings.heartbeat_seconds):
            conn.execute("UPDATE jobs SET lease_until=? WHERE id=? AND worker=? AND state='running'",
                         (db.now() + settings.lease_seconds, job_id, worker_id))
    finally:
        conn.close()


def process(conn: sqlite3.Connection, settings: Settings, job: sqlite3.Row, worker_id: str) -> str:
    job_id, version_id = job["id"], job["version_id"]
    t = db.now()

    if job["attempts"] > settings.max_attempts:
        with db.transaction(conn):
            msg = f"Gave up after {settings.max_attempts} attempts: {job['last_error'] or 'worker stopped'}"
            conn.execute("UPDATE jobs SET state='failed', updated_at=? WHERE id=?", (t, job_id))
            conn.execute("UPDATE versions SET status='failed', error=?, updated_at=? WHERE id=?",
                         (msg, t, version_id))
        return "failed"

    v = conn.execute(
        """SELECT v.*, d.display_name, d.id AS doc_id FROM versions v
           JOIN documents d ON d.id = v.document_id WHERE v.id = ?""", (version_id,)).fetchone()
    conn.execute("UPDATE versions SET status='indexing', updated_at=? WHERE id=? AND status='queued'",
                 (t, version_id))

    stop = threading.Event()
    beat = threading.Thread(target=_heartbeat, args=(settings, job_id, worker_id, stop), daemon=True)
    beat.start()
    try:
        try:
            data = file_path(settings, v["sha256"]).read_bytes()
            parsed = parse(v["display_name"], data)
            if not parsed.passages:
                raise ParseError("No text found in the document")
        except ParseError as exc:
            # The file itself is the problem; retrying will not help.
            with db.transaction(conn):
                _check_owner(conn, job_id, worker_id)
                t = db.now()
                conn.execute("UPDATE jobs SET state='failed', last_error=?, updated_at=? WHERE id=?",
                             (str(exc), t, job_id))
                conn.execute("UPDATE versions SET status='failed', error=?, updated_at=? WHERE id=?",
                             (str(exc), t, version_id))
            return "failed"

        _test_hook("after_parse")

        vectors = None
        if settings.retriever == "hybrid":
            try:
                from . import embeddings
                vectors = embeddings.embed([f"{p.heading}: {p.text}" for p in parsed.passages])
            except Exception as exc:
                # No model available (not installed, or no network and no cached weights): the
                # document still gets indexed and is fully searchable through BM25, it just
                # contributes no embedding candidates - same degrade-don't-fail rule as the
                # retriever side (see HybridRetriever in retrieval.py).
                log.warning("embeddings unavailable (%s); indexing %s without them",
                            exc, v["display_name"])

        with db.transaction(conn):
            _check_owner(conn, job_id, worker_id)
            t = db.now()
            _delete_passages(conn, version_id)  # makes a retried job idempotent
            for i, p in enumerate(parsed.passages):
                pid = conn.execute(
                    """INSERT INTO passages(version_id, ord, text, location, heading, page, line)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (version_id, i, p.text, p.location, p.heading, p.page, p.line)).lastrowid
                conn.execute("INSERT INTO passages_fts(rowid, text, heading) VALUES (?, ?, ?)",
                             (pid, p.text, p.heading))
                if vectors is not None:
                    conn.execute("INSERT INTO passage_vectors(passage_id, vector) VALUES (?, ?)",
                                 (pid, embeddings.to_blob(vectors[i])))

            current = conn.execute("SELECT current_version_id FROM documents WHERE id=?",
                                   (v["doc_id"],)).fetchone()["current_version_id"]
            if current is None or current < version_id:
                # Swap: the new version goes live and the old one leaves the index together.
                if current is not None:
                    _delete_passages(conn, current)
                    conn.execute("UPDATE versions SET status='superseded', updated_at=? WHERE id=?",
                                 (t, current))
                conn.execute("UPDATE documents SET current_version_id=? WHERE id=?", (version_id, v["doc_id"]))
                status = "ready"
            elif current == version_id:
                status = "ready"
            else:
                # A newer version finished first; this one is already out of date.
                _delete_passages(conn, version_id)
                status = "superseded"

            conn.execute(
                """UPDATE versions SET status=?, error=NULL, title=?, doc_version=?, full_text=?,
                   passage_count=?, indexed_at=?, updated_at=? WHERE id=?""",
                (status, parsed.title, parsed.doc_version, parsed.full_text, len(parsed.passages),
                 t, t, version_id))
            conn.execute("UPDATE jobs SET state='done', lease_until=NULL, updated_at=? WHERE id=?",
                         (t, job_id))
        return status
    except LostLease:
        log.warning("job %s was taken over by another worker; discarding my result", job_id)
        return "lost"
    except Exception as exc:  # unexpected: hand the job back for another attempt
        log.exception("job %s failed", job_id)
        conn.execute(
            """UPDATE jobs SET state='pending', worker=NULL, lease_until=NULL, last_error=?, updated_at=?
               WHERE id=? AND worker=?""", (repr(exc)[:500], db.now(), job_id, worker_id))
        return "retry"
    finally:
        stop.set()


def _check_owner(conn: sqlite3.Connection, job_id: int, worker_id: str) -> None:
    row = conn.execute("SELECT worker, state FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None or row["worker"] != worker_id or row["state"] != "running":
        raise LostLease()


def _delete_passages(conn: sqlite3.Connection, version_id: int) -> None:
    conn.execute("DELETE FROM passages_fts WHERE rowid IN (SELECT id FROM passages WHERE version_id=?)",
                 (version_id,))
    conn.execute(
        "DELETE FROM passage_vectors WHERE passage_id IN (SELECT id FROM passages WHERE version_id=?)",
        (version_id,))
    conn.execute("DELETE FROM passages WHERE version_id=?", (version_id,))


def _test_hook(point: str) -> None:
    """Lets the crash test kill the worker at an exact point. Does nothing in normal use."""
    if os.environ.get("DOCQA_CRASH_AT") == point:
        os._exit(17)
    delay = os.environ.get("DOCQA_SLOW_INDEX_SECONDS")
    if delay and point == "after_parse":
        time.sleep(float(delay))


def run_once(conn: sqlite3.Connection, settings: Settings, worker_id: str) -> str | None:
    job = claim(conn, settings, worker_id)
    if job is None:
        return None
    return process(conn, settings, job, worker_id)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s worker %(message)s")
    settings = load()
    conn = db.connect(settings.db_path)
    db.init(conn)
    worker_id = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    stopping = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopping.set())
    log.info("started as %s (data in %s)", worker_id, settings.data_dir)
    while not stopping.is_set():
        result = run_once(conn, settings, worker_id)
        if result:
            log.info("job finished: %s", result)
        else:
            stopping.wait(0.5)
    log.info("stopped")


if __name__ == "__main__":
    main()
