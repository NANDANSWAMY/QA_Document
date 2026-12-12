# Notes

## Approach

The brief's real problem is trust: people find an answer but aren't sure it's right or current.
So I built for verifiability first and cleverness second.

- **Small, citable passages.** Each passage is one clause, bullet, paragraph or table row, and
  keeps its page or line and its heading path. An answer can then point at one sentence rather
  than a page.
- **Refusing is a feature.** Whether to answer is decided in code, before any answerer runs,
  using IDF-weighted term coverage plus a check that the passage text really exists in the
  stored source. Sample question 8 (parental leave) is refused, and the reply says which words
  weren't found.
- **Currency is visible.** Each citation shows the document's own version number and when it
  was indexed. Only the live version of a document is searchable, so a replaced file can't leak
  into an answer.

## Main decisions

- **Keyword search (SQLite FTS5/BM25) with extractive answers, no model by default.** It meets
  the "runs with nothing" rule, it's fast (about 1 ms per answer over 20 documents), and every
  result can be explained. Retrieval and answering each sit behind a small interface.
- **SQLite for everything locally: metadata, job queue and search index.** One file and one
  transaction per state change. That one choice is what makes "a crash never loses work" and
  "a new version replaces the old cleanly" simple to get right. WAL mode lets the API read
  while the worker writes.
- **A job queue in the database with leases and heartbeats**, not an in-memory queue or a
  broker. Jobs survive restarts, several workers can run safely, and the crash test kills a
  real process.
- **Content-addressed storage.** The file's hash is its identity, so re-uploads dedupe under
  any name. The file *name* identifies a document, so a changed file with the same name is a
  new version.
- **Table rows become `Column: value` passages.** "P1" and "15 minutes" can never be split
  apart, and the row is still checked against the source cell by cell.
- **Flag disagreement instead of picking a winner.** If supported passages from different
  documents state different time limits, the answer says so. This came from noticing that the
  samples disagree on a stolen laptop: the remote-work policy says report within 2 hours, while
  the incident procedure says a suspected security incident must be reported within 1 hour.
  Today the incident passage doesn't match "laptop stolen" closely enough to be retrieved, so
  that pair isn't flagged yet. See below.

## What I left out, and why

- **Semantic search.** Keyword matching misses paraphrases. "How much notice to work overseas?"
  fails because the policy says "before travel". A short synonym list covers common cases. The
  real fix is an embedding retriever behind the same interface, with the same support check on
  top.
- **OCR for scanned PDFs.** These fail with a clear message instead.
- **Per-document permissions, multi-tenancy, conversation memory.** Excluded by the brief.
  (Document deletion was the one item here I did add after the first pass: `DELETE
  /api/documents/{name}`, with a UI button, since it was the obvious gap once I was using the
  app myself.)
- **Postgres and Blob adapters for Azure.** The Bicep describes the target. The seams for them
  exist, but I didn't write the adapters (see `infra/README.md`).

## With another week

1. An embedding retriever (local model, optional) blended with BM25. Measure it with
   `eval/run_eval.py` before and after, and tune the threshold against a larger set of
   questions that should be refused.
2. Cross-document conflict detection using topic similarity rather than shared keywords, so
   the 2-hour and 1-hour stolen-laptop rules are flagged together.
3. Show the difference between a document's old and new versions when it's replaced, and note
   in answers when a cited document changed recently.
4. Write the Postgres, Blob and Queue adapters, test them against Azurite and a local Postgres,
   and add CI that builds the image and validates the Bicep.

## How I used AI tools

I used Claude as a pair programmer. It drafted code and tests from my design decisions and
helped review edge cases. I reviewed and ran everything. I checked the design decisions against
the brief myself: the support check living in code, the lease-based job queue and the
single-transaction version swap. The evaluation set and the crash test are how I checked the
AI-written code instead of trusting it.
