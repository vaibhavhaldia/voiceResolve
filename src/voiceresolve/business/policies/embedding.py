"""Installed local dense embeddings; no downloads or paid-provider fallback."""

from dataclasses import dataclass
from typing import Protocol, Sequence
import os

import httpx
import numpy as np

from ...config import Settings
from ...providers.ollama import is_cloud_model


class EmbeddingError(RuntimeError):
    pass


@dataclass(frozen=True)
class EmbeddingIdentity:
    model: str
    digest: str


class Embedder(Protocol):
    def identity(self) -> EmbeddingIdentity: ...
    def embed(self, texts: Sequence[str], *, query: bool, identity: EmbeddingIdentity) -> list[list[float]]: ...


def normalized_vectors(vectors, count: int) -> list[list[float]]:
    try:
        values = np.asarray(vectors, dtype=np.float32)
    except (TypeError, ValueError, OverflowError):
        raise EmbeddingError("Invalid embedding vectors") from None
    if (values.ndim != 2 or values.shape[0] != count or not 1 <= values.shape[1] <= 4096
            or not np.isfinite(values).all()):
        raise EmbeddingError("Invalid embedding vector dimensions or values")
    norms = np.linalg.norm(values.astype(np.float64), axis=1)
    if not np.isfinite(norms).all() or np.any(norms <= 0):
        raise EmbeddingError("Invalid zero or nonfinite embedding")
    return (values / norms[:, None]).astype(np.float32).tolist()


class OllamaEmbedder:
    def __init__(self, settings: Settings, model: str):
        settings.validate_local_policy()
        if not model.strip() or is_cloud_model(model):
            raise EmbeddingError("Only installed local embedding models are supported")
        self.settings = settings
        self.model = model if ":" in model.rsplit("/", 1)[-1] else f"{model}:latest"

    @classmethod
    def from_env(cls):
        return cls(Settings.from_env(), os.environ.get("VOICE_POLICY_EMBEDDING_MODEL", "nomic-embed-text:v1.5"))

    def _client(self):
        return httpx.Client(base_url=self.settings.local_llm_origin, timeout=self.settings.timeout_seconds,
                            trust_env=False, follow_redirects=False)

    def _identity(self, client) -> EmbeddingIdentity:
        response = client.get("/api/tags")
        response.raise_for_status()
        for model in response.json()["models"]:
            digest = model.get("digest")
            if (model.get("name") == self.model and not model.get("remote_host") and not model.get("remote_model")
                    and model.get("size", 0) > 0 and isinstance(digest, str) and digest):
                return EmbeddingIdentity(self.model, digest)
        raise EmbeddingError("Requested embedding model is not installed locally")

    def identity(self) -> EmbeddingIdentity:
        try:
            with self._client() as client:
                return self._identity(client)
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
            raise EmbeddingError("Local embedding service unavailable or invalid") from None

    def embed(self, texts: Sequence[str], *, query: bool, identity: EmbeddingIdentity) -> list[list[float]]:
        if not 1 <= len(texts) <= 32 or any(not text.strip() or len(text) > 6000 for text in texts):
            raise EmbeddingError("Embedding batch exceeds permitted size")
        # Nomic retrieval models distinguish corpus and query inputs.
        prefix = "search_query: " if query else "search_document: "
        inputs = [prefix + text if self.model.startswith("nomic-embed-text") else text for text in texts]
        try:
            with self._client() as client:
                if self._identity(client) != identity:
                    raise EmbeddingError("Embedding model revision changed")
                response = client.post("/api/embed", json={"model": self.model, "input": inputs, "truncate": False})
                response.raise_for_status()
                data = response.json()
                if self._identity(client) != identity:
                    raise EmbeddingError("Embedding model revision changed")
                return normalized_vectors(data["embeddings"], len(texts))
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
            raise EmbeddingError("Local embedding request failed") from None
