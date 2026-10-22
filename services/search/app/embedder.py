"""Local text embeddings via fastembed (ONNX) — no torch, no network at import.

The fastembed model is constructed lazily on first use so that importing this
module never triggers a model download (tests monkeypatch ``get_embedder`` with
a deterministic fake, so they never download or load the ONNX model).
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.config import settings


@runtime_checkable
class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one dense vector per input text."""
        ...


class FastEmbedEmbedder:
    """Embedder backed by ``fastembed.TextEmbedding`` (ONNX runtime)."""

    def __init__(self, model_name: str | None = None) -> None:
        self._model_name = model_name or settings.embedding_model
        self._model = None

    def _get_model(self):
        # Lazy: importing/constructing here keeps module import free of the
        # heavy fastembed import and the first-use model download.
        if self._model is None:
            from fastembed import TextEmbedding

            self._model = TextEmbedding(model_name=self._model_name)
        return self._model

    def embed(self, texts: list[str]) -> list[list[float]]:
        model = self._get_model()
        return [list(v) for v in model.embed(texts)]


_embedder: Embedder | None = None


def get_embedder() -> Embedder:
    """Module-level singleton accessor (overridable in tests)."""
    global _embedder
    if _embedder is None:
        _embedder = FastEmbedEmbedder()
    return _embedder
