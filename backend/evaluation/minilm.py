"""The embedding model of the naive baseline, which was also the model of milestone 4.4."""

from collections.abc import Sequence
from functools import cached_property
from typing import TYPE_CHECKING

from copilot.embeddings import load_model

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

MODEL = "sentence-transformers/all-MiniLM-L6-v2"
REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
DIMENSION = 384


class MiniLmEmbedder:
    """It treats questions and texts alike, and reads up to 256 tokens."""

    model = f"{MODEL}@{REVISION}"
    max_tokens = 256

    @cached_property
    def _transformer(self) -> "SentenceTransformer":
        return load_model(MODEL, REVISION)

    def count_tokens(self, text: str) -> int:
        return len(self._transformer.tokenizer.encode(text, truncation=False, verbose=False))

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._transformer.encode(list(texts), batch_size=64, show_progress_bar=False)
        return [[float(value) for value in vector] for vector in vectors]

    def embed_question(self, question: str) -> list[float]:
        return self.embed([question])[0]
