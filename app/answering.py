"""Answerers turn supported passages into a short answer. They are swappable.

An answerer is only ever called after the support check has passed, so it never decides
*whether* to answer, only *how to phrase* an answer from passages already proven to exist.

* ExtractiveAnswerer (default): picks the sentence that best matches the question. No model.
* LlmAnswerer (optional, DOCQA_ANSWERER=llm): asks an OpenAI-compatible chat endpoint
  (Azure OpenAI works) to answer from the passages and quote them. Every quote it returns is
  checked against the passages in code; if any check fails, or the call fails, the
  extractive answer is used instead.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.request
from typing import Protocol

from .config import Settings
from .grounding import Scored
from .parsing import normalise
from .text import forms, query_terms, stems

log = logging.getLogger("docqa.answer")
CLAUSE_NO = re.compile(r"^\d+(\.\d+)+\s+")
SENTENCES = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")


class Answerer(Protocol):
    name: str

    def answer(self, question: str, evidence: list[Scored]) -> str: ...


class ExtractiveAnswerer:
    name = "extractive"

    def answer(self, question: str, evidence: list[Scored]) -> str:
        best = evidence[0].candidate
        terms = query_terms(question)
        sentences = SENTENCES.split(CLAUSE_NO.sub("", best.text)) or [best.text]

        def hits(sentence: str) -> int:
            words = stems(sentence)
            return sum(1 for t in terms if forms(t) & words)

        # Keep every sentence that is nearly as relevant as the best one, in document order,
        # so a rule and its exception ("only X ... requests for Y go to Z") stay together.
        scores = [hits(x) for x in sentences]
        keep = max(1, max(scores) - 1)
        return " ".join(x.strip() for x, n in zip(sentences, scores) if n >= keep)


class LlmAnswerer:
    name = "llm"

    def __init__(self, settings: Settings):
        if not (settings.llm_endpoint and settings.llm_api_key):
            raise ValueError("DOCQA_ANSWERER=llm needs DOCQA_LLM_ENDPOINT and DOCQA_LLM_API_KEY")
        self.settings = settings
        self.fallback = ExtractiveAnswerer()

    def answer(self, question: str, evidence: list[Scored]) -> str:
        sources = "\n".join(f"[{i + 1}] {s.candidate.text}" for i, s in enumerate(evidence))
        prompt = (
            "Answer the question using only the numbered passages. Reply as JSON: "
            '{"answer": "<one or two sentences>", "quotes": ["<exact text copied from a passage>"]}.\n\n'
            f"Passages:\n{sources}\n\nQuestion: {question}")
        try:
            reply = self._call(prompt)
            data = json.loads(reply[reply.index("{"): reply.rindex("}") + 1])
            quotes = data.get("quotes") or []
            pool = [normalise(s.candidate.text) for s in evidence]
            if not quotes or not all(any(normalise(q) in p for p in pool) for q in quotes):
                raise ValueError("model quoted text that is not in the passages")
            return str(data["answer"]).strip()
        except Exception as exc:  # any failure falls back to the model-free answer
            log.warning("LLM answer rejected (%s); using extractive answer", exc)
            return self.fallback.answer(question, evidence)

    def _call(self, prompt: str) -> str:
        s = self.settings
        body = {"messages": [{"role": "user", "content": prompt}], "temperature": 0}
        if s.llm_model:
            body["model"] = s.llm_model
        req = urllib.request.Request(
            s.llm_endpoint, data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json", "api-key": s.llm_api_key,
                     "Authorization": f"Bearer {s.llm_api_key}"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.load(resp)["choices"][0]["message"]["content"]


def get_answerer(settings: Settings) -> Answerer:
    if settings.answerer == "extractive":
        return ExtractiveAnswerer()
    if settings.answerer == "llm":
        return LlmAnswerer(settings)
    raise ValueError(f"Unknown answerer '{settings.answerer}'. Options: extractive, llm")
