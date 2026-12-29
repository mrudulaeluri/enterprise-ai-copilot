"""Turns text into vectors, with a model that runs on the CPU.

The model and its exact revision are fixed here. The Dockerfile downloads the same
revision into the image, so the container needs no network access to use it.
"""

from collections.abc import Sequence
from functools import cached_property
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

MODEL = "sentence-transformers/all-MiniLM-L6-v2"
REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
DIMENSION = 384
# The model ignores everything after this many tokens.
MAX_TOKENS = 256


class Embedder(Protocol):
    @property
    def model(self) -> str:
        """The name and revision. Vectors of different models cannot be compared."""

    @property
    def max_tokens(self) -> int: ...

    def count_tokens(self, text: str) -> int: ...

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class MiniLmEmbedder:
    """The baseline model. It is loaded on first use, because that takes some seconds."""

    model = f"{MODEL}@{REVISION}"
    max_tokens = MAX_TOKENS

    @cached_property
    def _transformer(self) -> "SentenceTransformer":
        from sentence_transformers import SentenceTransformer

        def load(local_only: bool) -> SentenceTransformer:
            return SentenceTransformer(
                MODEL, revision=REVISION, device="cpu", local_files_only=local_only
            )

        try:
            # Without this, the library asks the Hugging Face Hub about newer files each time.
            transformer = load(local_only=True)
        except OSError:  # There is no complete local copy yet.
            transformer = load(local_only=False)
        if transformer.max_seq_length != MAX_TOKENS:
            raise RuntimeError(f"the model reads {transformer.max_seq_length} tokens")
        return transformer

    def count_tokens(self, text: str) -> int:
        """Includes the two tokens that mark the start and the end."""
        return len(self._transformer.tokenizer.encode(text, truncation=False, verbose=False))

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._transformer.encode(list(texts), batch_size=64, show_progress_bar=False)
        return [[float(value) for value in vector] for vector in vectors]
