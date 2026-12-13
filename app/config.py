"""All settings come from environment variables so behaviour can be switched without code changes."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    retriever: str             # "fts" (SQLite FTS5 / BM25, default) or "hybrid" (+ local embeddings)
    answerer: str              # "extractive" (default, no model) or "llm" (optional)
    support_threshold: float   # share of the question's weighted terms a passage must cover
    top_k: int                 # passages returned with an answer
    lease_seconds: float       # how long a worker owns a job before others may take it over
    heartbeat_seconds: float
    max_attempts: int
    max_upload_mb: int
    llm_endpoint: str | None
    llm_api_key: str | None
    llm_model: str | None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "docqa.db"

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"


def load() -> Settings:
    return Settings(
        data_dir=Path(os.environ.get("DOCQA_DATA_DIR", "data")).resolve(),
        retriever=os.environ.get("DOCQA_RETRIEVER", "fts"),
        answerer=os.environ.get("DOCQA_ANSWERER", "extractive"),
        support_threshold=_float("DOCQA_SUPPORT_THRESHOLD", 0.6),
        top_k=_int("DOCQA_TOP_K", 3),
        lease_seconds=_float("DOCQA_LEASE_SECONDS", 15),
        heartbeat_seconds=_float("DOCQA_HEARTBEAT_SECONDS", 5),
        max_attempts=_int("DOCQA_MAX_ATTEMPTS", 3),
        max_upload_mb=_int("DOCQA_MAX_UPLOAD_MB", 20),
        llm_endpoint=os.environ.get("DOCQA_LLM_ENDPOINT"),
        llm_api_key=os.environ.get("DOCQA_LLM_API_KEY"),
        llm_model=os.environ.get("DOCQA_LLM_MODEL"),
    )
