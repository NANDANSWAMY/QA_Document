"""Local embedding model for semantic retrieval (DOCQA_RETRIEVER=hybrid).

Needs `pip install -r requirements-embeddings.txt`. Importing this module costs nothing extra
(no numpy, no sentence-transformers, no torch at module level) - every heavy import is inside
the function that needs it, so the default `fts` path, and merely importing this file to check
whether hybrid is available, never needs any of them. The one thing that can need the internet
in this whole project is the model's one-time weights download on first use anywhere (cached by
huggingface_hub afterwards, fully offline from then on) - callers are expected to catch failures
here and degrade to plain BM25 rather than let them propagate (see HybridRetriever).
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np  # only for type hints; `annotations` above defers them to strings

MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
DIM = 384

_model = None


def _get_model():
    global _model
    if _model is None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError:
            raise RuntimeError(
                "DOCQA_RETRIEVER=hybrid needs sentence-transformers: "
                "pip install -r requirements-embeddings.txt") from None
        _model = SentenceTransformer(MODEL_NAME)
    return _model


def embed(texts: list[str]) -> np.ndarray:
    """Unit-normalised embeddings, one row per text, so similarity is a plain dot product."""
    import numpy as np
    if not texts:
        return np.zeros((0, DIM), dtype=np.float32)
    vecs = _get_model().encode(list(texts), normalize_embeddings=True, show_progress_bar=False)
    return np.asarray(vecs, dtype=np.float32)


def to_blob(vector: np.ndarray) -> bytes:
    import numpy as np
    return np.asarray(vector, dtype=np.float32).tobytes()


def from_blob(blob: bytes) -> np.ndarray:
    import numpy as np
    return np.frombuffer(blob, dtype=np.float32)
