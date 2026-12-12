"""Answer quality and speed check. Runs fully in-process, no server or model needed.

    python eval/run_eval.py            # samples + extra samples + filler documents
    python eval/run_eval.py --docs 50  # more filler documents for the speed check

For every question in eval/questions.json it checks that the system either answers from the
expected document with the expected words, or refuses when it should. It also indexes enough
generated filler documents to reach the requested count (default 20) and reports how long
answers take. Exit code is non-zero if any check fails or answers are slower than 2 seconds.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TOPICS = ["Car Parking", "Kitchen Use", "Desk Booking", "Printing", "Visitor Access", "Recycling",
          "Meeting Rooms", "Training Budget", "Mobile Phone Allowance", "Library Loans", "Bike Storage",
          "Noise in Open Plan", "Plant Care", "Fire Warden Duties", "Lockers", "Courier Use",
          "Stationery Orders", "Event Catering", "Office Opening Hours", "Lost Property"]


def filler(topic: str, rng: random.Random) -> bytes:
    """A fictional, PII-free policy about a topic the questions never ask about."""
    n = rng.randint(2, 9)
    lines = [f"# {topic} Policy", "", f"**Owner:** Facilities  |  **Version:** 1.{n}", ""]
    for s in range(1, 5):
        lines += [f"## {s}. Section {s}", ""]
        for _ in range(rng.randint(3, 6)):
            lines.append(f"- {topic} requests are reviewed by the facilities team within {rng.randint(2, 20)} "
                         f"days and recorded in the facilities register.")
        lines += ["", f"Further detail about {topic.lower()} arrangements is available from the facilities "
                      "team. " * 3, ""]
    return "\n".join(lines).encode()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", type=int, default=20, help="total documents to index (default 20)")
    args = ap.parse_args()

    tmp = tempfile.mkdtemp(prefix="docqa-eval-")
    os.environ["DOCQA_DATA_DIR"] = tmp
    from app import db
    from app.answering import get_answerer
    from app.config import load
    from app.documents import submit
    from app.qa import ask
    from app.retrieval import get_retriever
    from app.worker import run_once

    settings = load()
    conn = db.connect(settings.db_path)
    db.init(conn)

    files = [p for p in sorted((ROOT / "samples").rglob("*")) if p.is_file() and p.name != "sample-questions.md"]
    for p in files:
        submit(conn, settings, p.name, p.read_bytes())
    rng = random.Random(7)
    for i in range(max(0, args.docs - len(files))):
        submit(conn, settings, f"filler-{i:02d}.md", filler(TOPICS[i % len(TOPICS)] + (f" {i}" if i >= len(TOPICS) else ""), rng))
    t0 = time.perf_counter()
    while run_once(conn, settings, "eval"):
        pass
    indexed = conn.execute("SELECT count(*) FROM documents WHERE current_version_id IS NOT NULL").fetchone()[0]
    print(f"Indexed {indexed} documents in {time.perf_counter() - t0:.2f}s\n")

    retriever, answerer = get_retriever(settings.retriever), get_answerer(settings)
    cases = json.loads((ROOT / "eval" / "questions.json").read_text())
    failures, known, times = 0, 0, []
    for case in cases:
        start = time.perf_counter()
        r = ask(conn, retriever, answerer, case["q"], settings.support_threshold, settings.top_k)
        times.append(time.perf_counter() - start)
        want_answer = case.get("supported", True)
        if want_answer:
            top = r["passages"][0] if r["passages"] else {}
            ok = r["supported"] and top.get("document") == case["doc"] and case["expect"] in (r["answer"] or "")
            shown = r["answer"] if r["supported"] else f"NO ANSWER ({r['detail']})"
        else:
            ok = not r["supported"]
            shown = "refused" if ok else f"ANSWERED: {r['answer']}"
        gap = case.get("known_gap")
        if not ok and gap:
            known += 1
            print(f"GAP   {case['q']}\n      {shown}\n      known limitation: {gap}")
            continue
        failures += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {case['q']}\n      {shown}")

    p95 = sorted(times)[max(0, int(len(times) * 0.95) - 1)]
    print(f"\n{len(cases) - failures - known}/{len(cases)} passed, {known} known gap(s), {failures} failed")
    print(f"Answer time over {indexed} documents: median {statistics.median(times) * 1000:.1f} ms, "
          f"p95 {p95 * 1000:.1f} ms, max {max(times) * 1000:.1f} ms (limit 2000 ms)")
    return 1 if failures or max(times) >= 2 else 0


if __name__ == "__main__":
    sys.exit(main())
