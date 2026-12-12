import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"
sys.path.insert(0, str(ROOT))


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCQA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DOCQA_LEASE_SECONDS", "1")
    monkeypatch.setenv("DOCQA_HEARTBEAT_SECONDS", "0.2")
    for var in ("DOCQA_CRASH_AT", "DOCQA_SLOW_INDEX_SECONDS", "DOCQA_ANSWERER"):
        monkeypatch.delenv(var, raising=False)
    from app.config import load
    return load()


@pytest.fixture
def conn(settings):
    from app import db
    c = db.connect(settings.db_path)
    db.init(c)
    yield c
    c.close()


def sample(name: str) -> bytes:
    return (SAMPLES / name).read_bytes()


def drain(conn, settings, worker_id="test-worker"):
    from app.worker import run_once
    results = []
    while (r := run_once(conn, settings, worker_id)) is not None:
        results.append(r)
    return results


def load_samples(conn, settings):
    from app.documents import submit
    for f in sorted(os.listdir(SAMPLES)):
        if (SAMPLES / f).is_file() and f != "sample-questions.md":
            submit(conn, settings, f, sample(f))
    drain(conn, settings)
