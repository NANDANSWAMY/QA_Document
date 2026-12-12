import os
import subprocess
import sys
import time

from app.documents import UploadError, delete_document, list_documents, submit
from app.worker import claim, process
from conftest import ROOT, drain, sample

import pytest

MD_V1 = b"# Leave Policy\n\nStaff get 20 days of annual leave each year.\n"
MD_V2 = b"# Leave Policy\n\nStaff get 25 days of annual leave each year.\n"


def passages(conn):
    return [r["text"] for r in conn.execute("SELECT text FROM passages ORDER BY id")]


def fts_rows(conn):
    return conn.execute("SELECT count(*) FROM passages_fts").fetchone()[0]


def test_upload_is_indexed_by_worker(conn, settings):
    r = submit(conn, settings, "leave.md", MD_V1)
    assert r.outcome == "queued"
    assert list_documents(conn)[0]["status"] == "queued"
    assert drain(conn, settings) == ["ready"]
    doc = list_documents(conn)[0]
    assert doc["status"] == "ready" and doc["current"]["passages"] == 1


def test_same_file_twice_is_a_duplicate(conn, settings):
    submit(conn, settings, "leave.md", MD_V1)
    again = submit(conn, settings, "leave.md", MD_V1)
    renamed = submit(conn, settings, "leave-copy.md", MD_V1)
    assert again.outcome == renamed.outcome == "duplicate"
    drain(conn, settings)
    drain(conn, settings)
    assert len(list_documents(conn)) == 1
    assert passages(conn) == ["Staff get 20 days of annual leave each year."]
    assert fts_rows(conn) == 1


def test_changed_file_replaces_old_version_cleanly(conn, settings):
    submit(conn, settings, "leave.md", MD_V1)
    drain(conn, settings)
    r = submit(conn, settings, "Leave.md", MD_V2)  # same document, case does not matter
    assert r.outcome == "new_version"
    # Until the new version is indexed, the old one keeps answering.
    assert passages(conn) == ["Staff get 20 days of annual leave each year."]
    doc = list_documents(conn)[0]
    assert doc["current"]["status"] == "ready" and doc["pending"]["status"] == "queued"
    drain(conn, settings)
    assert passages(conn) == ["Staff get 25 days of annual leave each year."]
    assert fts_rows(conn) == 1
    statuses = [r["status"] for r in conn.execute("SELECT status FROM versions ORDER BY id")]
    assert statuses == ["superseded", "ready"]


def test_going_back_to_an_older_file_makes_it_current_again(conn, settings):
    for data in (MD_V1, MD_V2, MD_V1):
        submit(conn, settings, "leave.md", data)
        drain(conn, settings)
    assert passages(conn) == ["Staff get 20 days of annual leave each year."]


def test_older_version_finishing_late_does_not_win(conn, settings):
    submit(conn, settings, "leave.md", MD_V1)
    submit(conn, settings, "leave.md", MD_V2)
    job1 = claim(conn, settings, "slow")      # takes v1
    drain(conn, settings, "fast")             # v2 indexed and live
    assert process(conn, settings, job1, "slow") == "superseded"
    assert passages(conn) == ["Staff get 25 days of annual leave each year."]


def test_unreadable_file_fails_without_retries(conn, settings):
    submit(conn, settings, "broken.pdf", b"%PDF-1.4 garbage")
    assert drain(conn, settings) == ["failed"]
    doc = list_documents(conn)[0]
    assert doc["status"] == "failed" and "PDF" in doc["pending"]["error"]


@pytest.mark.parametrize("name,data", [("x.exe", b"x"), ("empty.md", b""), ("", b"x")])
def test_bad_uploads_are_rejected(conn, settings, name, data):
    with pytest.raises(UploadError):
        submit(conn, settings, name, data)


def _run_worker(settings, **env):
    full = {**os.environ, "DOCQA_DATA_DIR": str(settings.data_dir), "PYTHONPATH": str(ROOT), **env}
    return subprocess.run([sys.executable, "-c",
                           "from app.worker import *; from app import db; from app.config import load;"
                           "s=load(); c=db.connect(s.db_path); print(run_once(c, s, 'proc'))"],
                          env=full, capture_output=True, text=True, timeout=60)


def test_worker_crash_loses_no_work(conn, settings):
    submit(conn, settings, "remote-work-and-vpn-policy.pdf", sample("remote-work-and-vpn-policy.pdf"))

    crashed = _run_worker(settings, DOCQA_CRASH_AT="after_parse", DOCQA_LEASE_SECONDS="1")
    assert crashed.returncode == 17
    # Nothing half-written is visible, and the job is still owned by the dead worker.
    assert passages(conn) == []
    job = conn.execute("SELECT state, attempts FROM jobs").fetchone()
    assert (job["state"], job["attempts"]) == ("running", 1)

    time.sleep(1.2)  # the dead worker's lease runs out
    assert drain(conn, settings) == ["ready"]
    assert len(passages(conn)) == 9
    assert conn.execute("SELECT attempts FROM jobs").fetchone()[0] == 2


def test_job_gives_up_after_max_attempts(conn, settings):
    submit(conn, settings, "leave.md", MD_V1)
    for _ in range(settings.max_attempts):
        assert _run_worker(settings, DOCQA_CRASH_AT="after_parse").returncode == 17
        time.sleep(1.1)
    assert drain(conn, settings) == ["failed"]
    assert "Gave up" in list_documents(conn)[0]["pending"]["error"]


def test_live_lease_is_not_stolen(conn, settings):
    submit(conn, settings, "leave.md", MD_V1)
    assert claim(conn, settings, "a") is not None
    assert claim(conn, settings, "b") is None


def test_deleting_a_document_removes_it_and_its_passages(conn, settings):
    submit(conn, settings, "leave.md", MD_V1)
    drain(conn, settings)
    assert delete_document(conn, "leave.md") is True
    assert list_documents(conn) == []
    assert passages(conn) == []
    assert fts_rows(conn) == 0
    assert conn.execute("SELECT count(*) FROM versions").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0


def test_deleting_an_unknown_document_is_a_no_op(conn, settings):
    assert delete_document(conn, "nothing-here.md") is False
