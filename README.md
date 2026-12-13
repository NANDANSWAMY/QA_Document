# Document Q&A with Sources

Upload policy documents (PDF or Markdown) and ask questions in plain English. Every answer
shows the exact passage it came from: the document, its version, the page or line and the
section. When the documents don't support an answer, the system says so and shows the closest
passages instead of guessing. That decision is made in code; no AI model is involved.

## Start it

```bash
docker compose up --build
```

Then open **http://localhost:8000** and drag in some files, or load the samples:

```bash
./scripts/load_samples.sh
```

No Docker? `./start.sh` does the same with Python 3.10+. It creates `.venv` on the first run
and starts the API and the worker together.

Nothing needs an API key, an account or the internet once the image is built.

## What's in it

| Requirement | Where it is |
|---|---|
| Upload page with live indexing status | `app/static/index.html`. Status arrives over server-sent events (`/api/documents/events`). |
| Answer with exact passages, document and location | `app/qa.py`. PDFs cite page and clause (`Page 1 · §3.1`). Markdown cites line and heading (`Line 8 · table row · Severity levels`). |
| Says so when unsupported, decided in code | `app/grounding.py`. See below. |
| Background worker; no duplicates; clean replacement; crash-safe | `app/worker.py`, `app/documents.py` |
| Swappable retrieval and answering; runs without a model | `app/retrieval.py` (`DOCQA_RETRIEVER=fts` or `hybrid`), `app/answering.py` (`DOCQA_ANSWERER=extractive` or `llm`) |
| Under 2 s with 20 documents; the page doesn't freeze while indexing | About 1 ms per answer (`python eval/run_eval.py`). Indexing runs in a separate process. |
| Simple API | `POST /api/documents`, `GET /api/documents`, `DELETE /api/documents/{name}`, `POST /api/ask`, `GET /api/health` |
| One command | `docker compose up --build` |
| Azure infrastructure as code | `infra/main.bicep`, with the reasoning in `infra/README.md` |

### How "is this supported?" is decided

A passage counts as support only if all three of these hold:

1. **It covers enough of the question.** Each key word in the question is weighted by how rare
   it is across all passages (IDF). The passage must contain at least 60% of that weight
   (`DOCQA_SUPPORT_THRESHOLD`). Rare words like *parental* or *P1* decide the outcome; common
   ones like *policy* barely count.
2. **It matches a specific word in its own text**, not just in its heading.
3. **Its text exists in the stored source** of that document version. This is a direct string
   check. Table rows are checked cell by cell.

If nothing passes, the reply is "The indexed documents don't answer this question", with the
coverage of the closest passage and the words that weren't found.

The answerer (extractive by default) only runs after this check has passed. The optional LLM
answerer must quote the passages, and every quote is checked in code. If a check fails, the
extractive answer is used instead.

### Uploads, versions and crashes

- **Same bytes again, under any name:** reported as a duplicate. Nothing new is created.
- **Changed file with an existing name:** becomes a new version. The old version keeps
  answering until the new one is indexed. Then both swap in one transaction, so there is never
  a moment with both versions live or neither.
- **Worker crash:** jobs are rows in SQLite with a lease and a heartbeat. If a worker dies, its
  lease runs out and the job is picked up again. Results are written in one transaction that
  first checks the job still belongs to that worker, so half-finished work is never visible.
  After 3 attempts the version is marked failed with the reason.
- **Unreadable file** (a broken or scanned PDF, the wrong type): it fails once, with a clear
  message, and isn't retried.

`tests/test_indexing.py::test_worker_crash_loses_no_work` kills a real worker process
mid-job and checks that nothing is lost.

## API

```bash
curl -F files=@samples/data-retention-policy.pdf localhost:8000/api/documents
curl localhost:8000/api/documents
curl -X POST localhost:8000/api/ask -H 'content-type: application/json' \
     -d '{"question": "How long are backups kept?"}'
```

A supported answer looks like this (some fields trimmed):

```json
{
  "supported": true,
  "answer": "Backups are retained for 35 days.",
  "passages": [{
    "document": "data-retention-policy.pdf", "doc_version": "1.4",
    "location": "Page 1 · §2.3", "text": "2.3 Backups are retained for 35 days.",
    "support": 1.0, "role": "evidence"
  }],
  "sources_differ": null,
  "elapsed_ms": 1
}
```

## Settings

| Variable | Default | |
|---|---|---|
| `DOCQA_SUPPORT_THRESHOLD` | `0.6` | Share of the question a passage must cover |
| `DOCQA_ANSWERER` | `extractive` | `llm` uses any OpenAI-compatible chat endpoint (Azure OpenAI works) |
| `DOCQA_LLM_ENDPOINT`, `DOCQA_LLM_API_KEY`, `DOCQA_LLM_MODEL` | — | Only needed for `llm` |
| `DOCQA_RETRIEVER` | `fts` | SQLite FTS5 with BM25. `hybrid` adds a local embedding model (needs `pip install -r requirements-embeddings.txt`) for recall on passages that paraphrase the question; it never changes what counts as supported, since grounding only ever scores literal, IDF-weighted term overlap. Its model needs the internet once, to download its weights the first time it runs anywhere - if that fails (no network, nothing installed), it logs a warning and falls back to plain BM25 instead of failing to start |
| `DOCQA_BASIC_AUTH` | off | `user:password` turns on one shared login |
| `DOCQA_DATA_DIR` | `./data` | Database and stored files |

## Tests and evaluation

```bash
pip install -r requirements-dev.txt
pytest                      # 46 tests: parsing, indexing, crashes, versions, answers, API
                            # (3 of those need `pip install -r requirements-embeddings.txt`
                            #  and are skipped otherwise)
python eval/run_eval.py     # 32 questions over 20 documents, plus timing
```

The evaluation uses the provided samples, two fictional policies of my own
(`samples/extra/`), and generated filler documents. It currently passes 31 of 32 questions. The
one gap is listed in the output, with the reason.

## Layout

```
app/
  parsing.py     PDF/Markdown → passages with page/line and heading
  documents.py   uploads: dedupe, versions, jobs
  worker.py      background indexing with leases
  retrieval.py   Retriever interface + SQLite FTS5; optional hybrid (+ embeddings.py)
  embeddings.py  optional local embedding model for DOCQA_RETRIEVER=hybrid
  grounding.py   the support check (no model)
  answering.py   Answerer interface: extractive, optional LLM
  qa.py          retrieve → check → answer
  api.py         FastAPI routes and SSE
  static/        the web page
eval/            questions and the evaluation script
infra/           Bicep and design notes
```

See [NOTES.md](NOTES.md) for my approach, decisions, what I left out and how I used AI tools.
