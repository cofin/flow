"""Embedding provider abstractions backed by Vertebra (`vertebra.embeddings`)."""

from __future__ import annotations

import hashlib
import importlib
import math
import os
import re
from collections.abc import Sequence
from typing import Any, Protocol, runtime_checkable

__all__ = (
    "DEFAULT_EMBEDDING_DIMENSIONS",
    "DEFAULT_GEMMA_MODEL",
    "DEFAULT_STATIC_MODEL",
    "DeterministicHashEmbedder",
    "EmbeddingGemmaProvider",
    "EmbeddingProvider",
    "FastEmbedProvider",
    "NullEmbeddingProvider",
    "VertebraEmbeddingProvider",
    "resolve_embedding_provider",
    "truncate_and_normalize",
)

DEFAULT_GEMMA_MODEL = "google/embeddinggemma-300m"
DEFAULT_VERTEBRA_GEMMA_MODEL = "embeddinggemma-2-270m"
DEFAULT_STATIC_MODEL = "minishlab/potion-base-8M"
DEFAULT_EMBEDDING_DIMENSIONS = 256
_TOKEN_RE = re.compile(r"[a-z0-9_]{2,}")


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Protocol implemented by local, Vertebra, and test-time text embedding backends."""

    @property
    def model_name(self) -> str:
        """Return the canonical model identifier recorded in the catalog."""
        ...

    @property
    def dimensions(self) -> int:
        """Return the output vector width stored in catalog vector columns."""
        ...

    @property
    def enabled(self) -> bool:
        """Return True when semantic vector indexing and search are active."""
        ...

    def embed_documents(self, items: Sequence[tuple[str, str]]) -> list[list[float]]:
        """Embed ``(title, text)`` document pairs into L2-normalized vectors."""
        ...

    def embed_query(self, query: str) -> list[float]:
        """Embed a search query into an L2-normalized vector."""
        ...


def truncate_and_normalize(vector: Sequence[float], target_dim: int) -> list[float]:
    """Slice a Matryoshka embedding to ``target_dim`` and re-normalize to unit L2 length."""
    if target_dim <= 0:
        msg = f"target_dim must be positive, got {target_dim}"
        raise ValueError(msg)
    sliced = [float(val) for val in vector[:target_dim]]
    if len(sliced) < target_dim:
        sliced.extend(0.0 for _ in range(target_dim - len(sliced)))
    norm = math.sqrt(sum(val * val for val in sliced))
    if norm <= 1e-12:
        return sliced
    return [val / norm for val in sliced]


class NullEmbeddingProvider:
    """No-op embedder used when semantic vector indexing is disabled."""

    def __init__(self, dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS) -> None:
        self._dimensions = dimensions

    @property
    def model_name(self) -> str:
        """Return sentinel model identifier for disabled embeddings."""
        return "none"

    @property
    def dimensions(self) -> int:
        """Return configured vector column width."""
        return self._dimensions

    @property
    def enabled(self) -> bool:
        """Return False so callers skip vector computation."""
        return False

    def embed_documents(self, items: Sequence[tuple[str, str]]) -> list[list[float]]:
        """Return an empty vector batch when embeddings are disabled."""
        _ = items
        return []

    def embed_query(self, query: str) -> list[float]:
        """Return a zero vector when embeddings are disabled."""
        _ = query
        return [0.0] * self._dimensions


class DeterministicHashEmbedder:
    """Hermetic feature-hashing embedder for offline tests and air-gapped environments."""

    def __init__(self, dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS) -> None:
        self._dimensions = dimensions
        self.embed_calls = 0

    @property
    def model_name(self) -> str:
        """Return deterministic hash model identifier."""
        return f"deterministic-hash-{self._dimensions}"

    @property
    def dimensions(self) -> int:
        """Return hash projection vector width."""
        return self._dimensions

    @property
    def enabled(self) -> bool:
        """Return True because hash vectors support cosine retrieval."""
        return True

    def embed_documents(self, items: Sequence[tuple[str, str]]) -> list[list[float]]:
        """Project ``(title, text)`` pairs into signed L2-normalized token hash vectors."""
        self.embed_calls += len(items)
        return [self._hash_text(f"{title} {title} {body}") for title, body in items]

    def embed_query(self, query: str) -> list[float]:
        """Project ``query`` into the same signed L2-normalized token hash space."""
        return self._hash_text(query)

    def _hash_text(self, text: str) -> list[float]:
        """Compute a signed CountSketch vector over lowercased lexical tokens."""
        vec = [0.0] * self._dimensions
        tokens = _TOKEN_RE.findall(text.lower())
        for token in tokens:
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "little") % self._dimensions
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[bucket] += sign
        return truncate_and_normalize(vec, self._dimensions)


class VertebraEmbeddingProvider:
    """Adapter bridging any ``vertebra.embeddings.Embedder`` into synchronous ``EmbeddingProvider`` calls."""

    def __init__(
        self,
        embedder: Any,
        *,
        dimensions: int | None = None,
        model_label: str | None = None,
    ) -> None:
        self._embedder = embedder
        self._dimensions = int(dimensions or embedder.dimensions)
        self._model_label = model_label or f"{embedder.model}:{self._dimensions}"

    @property
    def model_name(self) -> str:
        """Return canonical Vertebra embedder model identifier."""
        return self._model_label

    @property
    def dimensions(self) -> int:
        """Return target vector dimensionality."""
        return self._dimensions

    @property
    def enabled(self) -> bool:
        """Return True because Vertebra embedders emit dense vectors."""
        return True

    @property
    def inner(self) -> Any:
        """Return the underlying ``vertebra.embeddings.Embedder`` instance."""
        return self._embedder

    def embed_documents(self, items: Sequence[tuple[str, str]]) -> list[list[float]]:
        """Embed ``(title, text)`` pairs via ``embed_many_sync`` and L2-normalize to ``dimensions``."""
        if not items:
            return []
        titles: list[str | None] = [title.strip() or None for title, _ in items]
        texts: list[str] = [body.strip() or (title.strip() or " ") for title, body in items]
        batch = self._embedder.embed_many_sync(texts, task="document", titles=titles)
        rows: list[list[float]] = batch.to_list()
        return [truncate_and_normalize(row, self._dimensions) for row in rows]

    def embed_query(self, query: str) -> list[float]:
        """Embed ``query`` via ``embed_query_sync`` and L2-normalize to ``dimensions``."""
        cleaned = query.strip()
        if not cleaned:
            return [0.0] * self._dimensions
        view = self._embedder.embed_query_sync(cleaned)
        return truncate_and_normalize(view.to_list(), self._dimensions)


class EmbeddingGemmaProvider:
    """Local EmbeddingGemma ONNX embedder pooled via ``vertebra.embeddings.GemmaEmbedder``."""

    QUANTIZED_MODEL_NAME = "google/embeddinggemma-300m-q8"
    NATIVE_DIMENSIONS = 768

    def __init__(
        self,
        *,
        dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS,
        quantized: bool = False,
        cache_dir: str | None = None,
        model: str | None = None,
    ) -> None:
        if dimensions not in (128, 256, 512, 768):
            msg = f"EmbeddingGemma Matryoshka dimensions must be one of 128, 256, 512, or 768; got {dimensions}"
            raise ValueError(msg)
        self._dimensions = dimensions
        self._quantized = quantized
        self._cache_dir = cache_dir
        self._requested_model = model
        self._delegate: VertebraEmbeddingProvider | None = None

    @property
    def model_name(self) -> str:
        """Return model identifier scoped by quantization variant and MRL dimension."""
        if self._requested_model:
            return f"{self._requested_model}:mrl-{self._dimensions}"
        base = self.QUANTIZED_MODEL_NAME if self._quantized else DEFAULT_GEMMA_MODEL
        return f"{base}:mrl-{self._dimensions}"

    @property
    def dimensions(self) -> int:
        """Return configured Matryoshka vector width."""
        return self._dimensions

    @property
    def enabled(self) -> bool:
        """Return True because EmbeddingGemma produces semantic vectors."""
        return True

    @staticmethod
    def format_query(query: str) -> str:
        """Format a retrieval query with EmbeddingGemma's asymmetric search task prefix."""
        cleaned = query.strip()
        return f"task: search result | query: {cleaned}"

    @staticmethod
    def format_document(title: str, text: str) -> str:
        """Format a document with EmbeddingGemma's title-aware retrieval prompt."""
        clean_title = title.strip() or "none"
        return f"title: {clean_title} | text: {text.strip()}"

    def embed_documents(self, items: Sequence[tuple[str, str]]) -> list[list[float]]:
        """Embed ``(title, text)`` documents via Vertebra ``GemmaEmbedder``."""
        if not items:
            return []
        return self._ensure_delegate().embed_documents(items)

    def embed_query(self, query: str) -> list[float]:
        """Embed ``query`` via Vertebra ``GemmaEmbedder``."""
        return self._ensure_delegate().embed_query(query)

    def _ensure_delegate(self) -> VertebraEmbeddingProvider:
        """Lazily construct the Vertebra ``GemmaEmbedder`` delegate on first inference."""
        if self._delegate is not None:
            return self._delegate
        ve = importlib.import_module("vertebra.embeddings")
        target_model = self._requested_model or DEFAULT_VERTEBRA_GEMMA_MODEL
        precision = "int8" if self._quantized else "fp32"
        gemma = ve.GemmaEmbedder(
            model=target_model,
            dimensions=self._dimensions,
            precision=precision,
            source=self._cache_dir,
        )
        self._delegate = VertebraEmbeddingProvider(
            gemma,
            dimensions=self._dimensions,
            model_label=self.model_name,
        )
        return self._delegate


class FastEmbedProvider:
    """Local ONNX ``FastEmbedder`` provider pooled through Vertebra's ``EmbeddingBroker``."""

    def __init__(
        self,
        model_name: str = "BAAI/bge-small-en-v1.5",
        *,
        dimensions: int = 384,
        cache_dir: str | None = None,
    ) -> None:
        self._raw_model_name = model_name
        self._dimensions = dimensions
        self._cache_dir = cache_dir
        self._delegate: VertebraEmbeddingProvider | None = None

    @property
    def model_name(self) -> str:
        """Return configured fastembed model name."""
        return self._raw_model_name

    @property
    def dimensions(self) -> int:
        """Return vector dimensionality."""
        return self._dimensions

    @property
    def enabled(self) -> bool:
        """Return True because FastEmbedder produces dense vectors."""
        return True

    def embed_documents(self, items: Sequence[tuple[str, str]]) -> list[list[float]]:
        """Embed ``(title, text)`` pairs via Vertebra ``FastEmbedder``."""
        if not items:
            return []
        return self._ensure_delegate().embed_documents(items)

    def embed_query(self, query: str) -> list[float]:
        """Embed ``query`` via Vertebra ``FastEmbedder``."""
        return self._ensure_delegate().embed_query(query)

    def _ensure_delegate(self) -> VertebraEmbeddingProvider:
        """Lazily construct the underlying Vertebra ``FastEmbedder`` instance."""
        if self._delegate is not None:
            return self._delegate
        ve = importlib.import_module("vertebra.embeddings")
        fe = ve.FastEmbedder(
            model=self._raw_model_name,
            dimensions=self._dimensions,
            cache_dir=self._cache_dir,
        )
        self._delegate = VertebraEmbeddingProvider(
            fe,
            dimensions=self._dimensions,
            model_label=self._raw_model_name,
        )
        return self._delegate


def resolve_embedding_provider(
    backend: str | None = None,
    *,
    dimensions: int | None = None,
) -> EmbeddingProvider:
    """Resolve an ``EmbeddingProvider`` from CLI flags or ``FLOW_CATALOG_*`` environment variables."""
    chosen = (backend or os.environ.get("FLOW_CATALOG_EMBEDDER") or "static").strip().lower()
    raw_dim = dimensions or int(os.environ.get("FLOW_CATALOG_EMBED_DIM", str(DEFAULT_EMBEDDING_DIMENSIONS)))
    cache_dir = os.environ.get("FLOW_CATALOG_MODEL_CACHE")
    quantized = os.environ.get("FLOW_CATALOG_GEMMA_QUANTIZED", "0").strip().lower() in {"1", "true", "yes"}

    if chosen in {"none", "off", "disabled", "bm25"}:
        return NullEmbeddingProvider(dimensions=raw_dim)
    if chosen in {"deterministic", "hash"}:
        return DeterministicHashEmbedder(dimensions=raw_dim)
    if chosen in {"static", "potion", DEFAULT_STATIC_MODEL.lower()}:
        ve = importlib.import_module("vertebra.embeddings")
        static_emb = ve.StaticEmbedder(model=DEFAULT_STATIC_MODEL, dimensions=raw_dim)
        return VertebraEmbeddingProvider(
            static_emb,
            dimensions=raw_dim,
            model_label=f"{DEFAULT_STATIC_MODEL}:{raw_dim}",
        )
    if chosen in {"vertex", "gemini-embedding-001"}:
        ve = importlib.import_module("vertebra.embeddings")
        vertex_emb = ve.VertexEmbedder(dimensions=raw_dim)
        return VertebraEmbeddingProvider(vertex_emb, dimensions=raw_dim)
    if chosen in {"gemini"}:
        ve = importlib.import_module("vertebra.embeddings")
        gemini_emb = ve.GeminiEmbedder(dimensions=raw_dim)
        return VertebraEmbeddingProvider(gemini_emb, dimensions=raw_dim)
    if chosen in {"gemma", "embeddinggemma", DEFAULT_GEMMA_MODEL.lower(), DEFAULT_VERTEBRA_GEMMA_MODEL}:
        req_model = DEFAULT_VERTEBRA_GEMMA_MODEL if chosen == DEFAULT_VERTEBRA_GEMMA_MODEL else None
        return EmbeddingGemmaProvider(dimensions=raw_dim, quantized=quantized, cache_dir=cache_dir, model=req_model)
    if chosen in {"bge", "bge-small", "baai/bge-small-en-v1.5"}:
        bge_dim = dimensions or int(os.environ.get("FLOW_CATALOG_EMBED_DIM", "384"))
        return FastEmbedProvider("BAAI/bge-small-en-v1.5", dimensions=bge_dim, cache_dir=cache_dir)
    return FastEmbedProvider(backend or DEFAULT_GEMMA_MODEL, dimensions=raw_dim, cache_dir=cache_dir)
