"""HTTP API and the web page.

POST /api/documents          upload one or more files (multipart field "files")
GET  /api/documents          documents with their live and pending versions
DELETE /api/documents/{name} remove a document and all its versions
GET  /api/documents/events   server-sent events: the document list whenever it changes
POST /api/ask                {"question": "..."} -> answer, passages, or "not supported"
GET  /api/health             database, queue and configuration
"""
from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import db
from .answering import Answerer, LlmAnswerer, get_answerer
from .config import load
from .documents import UploadError, delete_document, list_documents, submit
from .qa import ask
from .retrieval import get_retriever

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load()
    conn = db.connect(settings.db_path)
    db.init(conn)
    conn.close()
    app.state.settings = settings
    app.state.retriever = get_retriever(settings.retriever)
    app.state.answerer = get_answerer(settings)
    yield


app = FastAPI(title="Document Q&A with Sources", lifespan=lifespan)


@app.middleware("http")
async def basic_login(request: Request, call_next):
    """Optional single shared login: set DOCQA_BASIC_AUTH=user:password to turn it on."""
    expected = os.environ.get("DOCQA_BASIC_AUTH")
    if expected and request.url.path != "/api/health":
        header = request.headers.get("authorization", "")
        given = ""
        if header.lower().startswith("basic "):
            try:
                given = base64.b64decode(header[6:]).decode()
            except ValueError:
                given = ""
        if not secrets.compare_digest(given, expected):
            return JSONResponse({"detail": "Login required"}, status_code=401,
                                headers={"WWW-Authenticate": 'Basic realm="docqa"'})
    return await call_next(request)


def get_conn(request: Request):
    conn = db.connect(request.app.state.settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.post("/api/documents", status_code=202)
async def upload(request: Request, files: list[UploadFile], conn=Depends(get_conn)):
    settings = request.app.state.settings
    limit = settings.max_upload_mb * 1024 * 1024
    results = []
    for f in files:
        data = await f.read(limit + 1)
        try:
            r = await anyio.to_thread.run_sync(submit, conn, settings, f.filename or "", data)
            results.append({"file": f.filename, "document": r.document, "version_id": r.version_id,
                            "outcome": r.outcome, "status": r.status})
        except UploadError as exc:
            results.append({"file": f.filename, "error": str(exc)})
    if all("error" in r for r in results):
        raise HTTPException(400, detail=results)
    return {"results": results}


@app.get("/api/documents")
def documents(conn=Depends(get_conn)):
    return {"documents": list_documents(conn)}


@app.delete("/api/documents/{name}")
def remove(name: str, conn=Depends(get_conn)):
    if not delete_document(conn, name):
        raise HTTPException(404, "Document not found")
    return {"deleted": name}


@app.get("/api/documents/events")
async def document_events(request: Request):
    settings = request.app.state.settings

    def snapshot() -> str:
        conn = db.connect(settings.db_path)
        try:
            return json.dumps({"documents": list_documents(conn)})
        finally:
            conn.close()

    async def stream():
        last, idle = None, 0
        while not await request.is_disconnected():
            current = await anyio.to_thread.run_sync(snapshot)
            if current != last:
                last, idle = current, 0
                yield f"data: {current}\n\n"
            else:
                idle += 1
                if idle % 30 == 0:
                    yield ": keep-alive\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    # Bring-your-own-key: set all three to answer this one question with an LLM instead of
    # the default extractive answerer, without restarting the server with DOCQA_ANSWERER=llm.
    # The key is used for this request only and never stored server-side.
    llm_endpoint: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None


def _answerer_for(body: Question, request: Request) -> Answerer:
    if body.llm_endpoint and body.llm_api_key:
        s = dataclasses.replace(request.app.state.settings, answerer="llm",
                                llm_endpoint=body.llm_endpoint, llm_api_key=body.llm_api_key,
                                llm_model=body.llm_model)
        return LlmAnswerer(s)
    return request.app.state.answerer


@app.post("/api/ask")
def ask_question(body: Question, request: Request, conn=Depends(get_conn)):
    if not body.question.strip():
        raise HTTPException(400, "Question is empty")
    s = request.app.state.settings
    return ask(conn, request.app.state.retriever, _answerer_for(body, request), body.question,
               s.support_threshold, s.top_k)


@app.get("/api/health")
def health(request: Request, conn=Depends(get_conn)):
    s = request.app.state.settings
    jobs = {r["state"]: r["n"] for r in conn.execute("SELECT state, count(*) AS n FROM jobs GROUP BY state")}
    return {"ok": True, "retriever": s.retriever, "answerer": s.answerer,
            "support_threshold": s.support_threshold, "jobs": jobs}
