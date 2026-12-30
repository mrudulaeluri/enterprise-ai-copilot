"""Turns text into vectors, with a model that runs on the CPU.

The model and its exact revision are fixed here. The Dockerfile downloads the same
revision into the image, so the container needs no network access to use it.
"""

from collections.abc import Sequence
from functools import cached_property
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

MODEL = "intfloat/e5-base-v2"
REVISION = "f52bf8ec8c7124536f0efb74aca902b2995e5bcd"
DIMENSION = 768
# The longest chunk. The model reads up to 512 tokens, so there is room for the prefix.
MAX_TOKENS = 256
# The model was trained with these. Without them it finds less.
_QUESTION, _PASSAGE = "query: ", "passage: "


class Embedder(Protocol):
    @property
    def model(self) -> str:
        """The name and revision. Vectors of different models cannot be compared."""

    @property
    def max_tokens(self) -> int:
        """How long a chunk may be."""

    def count_tokens(self, text: str) -> int: ...

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """The vectors of texts that are searched."""

    def embed_question(self, question: str) -> list[float]: ...


def load_model(name: str, revision: str) -> "SentenceTransformer":
    from sentence_transformers import SentenceTransformer

    def load(local_only: bool) -> SentenceTransformer:
        return SentenceTransformer(
            name,
            revision=revision,
            device="cpu",
            local_files_only=local_only,
            trust_remote_code=False,
            model_kwargs={"use_safetensors": True, "dtype": "float32"},
        )

    try:
        # Without this, the library asks the Hugging Face Hub about newer files each time.
        return load(local_only=True)
    except OSError:  # There is no complete local copy yet.
        return load(local_only=False)


class E5Embedder:
    """It is loaded on first use, because that takes some seconds."""

    model = f"{MODEL}@{REVISION}"
    max_tokens = MAX_TOKENS

    @cached_property
    def _transformer(self) -> "SentenceTransformer":
        return load_model(MODEL, REVISION)

    def count_tokens(self, text: str) -> int:
        """Includes the two tokens that mark the start and the end, but not the prefix."""
        return len(self._transformer.tokenizer.encode(text, truncation=False, verbose=False))

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return self._embed([_PASSAGE + text for text in texts])

    def embed_question(self, question: str) -> list[float]:
        return self._embed([_QUESTION + question])[0]

    def _embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._transformer.encode(texts, batch_size=64, show_progress_bar=False)
        return [[float(value) for value in vector] for vector in vectors]
