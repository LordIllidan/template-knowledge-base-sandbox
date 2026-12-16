"""Embedding models. `HashEmbedder` is deterministic and offline (development, CI, eval baselines);
`OpenAICompatibleEmbedder` calls any /v1/embeddings endpoint: OpenAI (the production default), Azure OpenAI,
Ollama, vLLM, TEI."""

import hashlib
import math
import re
import time
from collections.abc import Callable, Sequence

import httpx

from kb.application.ports import EmbeddingSpace
from kb.application.usage import UsageMeter
from kb.domain.text import normalize_label

_WORD = re.compile(r"\w+")
_RETRYABLE = {408, 409, 429, 500, 502, 503, 504}


class HashEmbedder:
    """Feature hashing of words and character trigrams: lexical similarity, no semantics. Good enough to
    exercise the vector path deterministically; use a real model in production."""

    def __init__(self, space: EmbeddingSpace) -> None:
        self._space = space

    @property
    def space(self) -> EmbeddingSpace:
        return self._space

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self._space.dimensions
        for word in _WORD.findall(normalize_label(text)):
            features = [word] + [f"#{word[i : i + 3]}" for i in range(max(1, len(word) - 2))]
            for feature in features:
                digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
                index = int.from_bytes(digest[:4], "little") % len(vector)
                vector[index] += 1.0 if digest[4] & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / norm for v in vector]


class OpenAICompatibleEmbedder:
    """Sends texts in batches of `batch_size`, retries rate limits and server errors with exponential backoff
    (honouring Retry-After) and checks every vector's dimension against the embedding space.
    `send_dimensions` asks the model for the space's dimension (OpenAI text-embedding-3-*: shorter vectors,
    smaller index); leave it off for endpoints that reject the parameter."""

    def __init__(
        self,
        space: EmbeddingSpace,
        base_url: str,
        api_key: str,
        client: httpx.Client | None = None,
        *,
        batch_size: int = 128,
        send_dimensions: bool = False,
        max_attempts: int = 5,
        sleep: Callable[[float], None] = time.sleep,
        usage: UsageMeter | None = None,
    ) -> None:
        self._space = space
        self._client = client or httpx.Client(base_url=base_url.rstrip("/"), timeout=60.0)
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._batch_size = batch_size
        self._send_dimensions = send_dimensions
        self._max_attempts = max_attempts
        self._sleep = sleep
        self._usage = usage

    @property
    def space(self) -> EmbeddingSpace:
        return self._space

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            vectors += self._embed_batch(texts[start : start + self._batch_size])
        return vectors

    def _embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        body: dict[str, object] = {"model": self._space.model, "input": list(texts), "encoding_format": "float"}
        if self._send_dimensions:
            body["dimensions"] = self._space.dimensions
        response = self._post(body)
        payload = response.json()
        if self._usage is not None:
            self._usage.record(self._space.model, int((payload.get("usage") or {}).get("prompt_tokens", 0)))
        data = sorted(payload["data"], key=lambda item: int(item["index"]))
        vectors = [[float(v) for v in item["embedding"]] for item in data]
        if len(vectors) != len(texts):
            raise ValueError(f"embedding endpoint returned {len(vectors)} vectors for {len(texts)} texts")
        if any(len(v) != self._space.dimensions for v in vectors):
            raise ValueError(f"embedding model returned a dimension other than {self._space.dimensions}")
        return vectors

    def _post(self, body: dict[str, object]) -> httpx.Response:
        for attempt in range(1, self._max_attempts + 1):
            response = self._client.post("/embeddings", json=body, headers=self._headers)
            if response.status_code not in _RETRYABLE or attempt == self._max_attempts:
                response.raise_for_status()
                return response
            self._sleep(_retry_delay(response, attempt))
        raise AssertionError("unreachable")  # pragma: no cover


def _retry_delay(response: httpx.Response, attempt: int) -> float:
    retry_after = response.headers.get("retry-after", "")
    try:
        return min(float(retry_after), 60.0)
    except ValueError:
        return float(min(2 ** (attempt - 1), 30))
