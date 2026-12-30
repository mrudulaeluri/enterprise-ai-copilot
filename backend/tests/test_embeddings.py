"""Tests for how the embedding model is loaded and used, with a made up library."""

import sys
from types import ModuleType, SimpleNamespace

import pytest

from copilot.embeddings import MODEL, REVISION, E5Embedder


class Library:
    """Remembers how the model was loaded, and which texts it got."""

    def __init__(self, *, has_local_copy: bool = True) -> None:
        self.has_local_copy = has_local_copy
        self.loads: list[bool] = []  # Whether each load was local only.
        self.texts: list[str] = []

    def load(self, name: str, *, local_files_only: bool, **options: object) -> SimpleNamespace:
        assert (name, options["revision"], options["device"]) == (MODEL, REVISION, "cpu")
        assert options["trust_remote_code"] is False
        assert options["model_kwargs"] == {"use_safetensors": True, "dtype": "float32"}
        self.loads.append(local_files_only)
        if local_files_only and not self.has_local_copy:
            raise OSError("no local copy")
        return SimpleNamespace(encode=self.encode)

    def encode(self, texts: list[str], **options: object) -> list[list[float]]:
        del options
        self.texts += texts
        return [[1.0] for _ in texts]


def install(monkeypatch: pytest.MonkeyPatch, library: Library) -> Library:
    module = ModuleType("sentence_transformers")
    module.SentenceTransformer = library.load  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", module)
    return library


def test_local_copy_is_used_without_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    library = install(monkeypatch, Library())

    assert E5Embedder().embed(["a"]) == [[1.0]]
    assert library.loads == [True]


def test_model_is_downloaded_if_there_is_no_local_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    library = install(monkeypatch, Library(has_local_copy=False))

    assert E5Embedder().embed(["a"]) == [[1.0]]
    assert library.loads == [True, False]


def test_questions_and_passages_get_the_prefixes_of_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    library = install(monkeypatch, Library())
    embedder = E5Embedder()

    embedder.embed(["The gate opens at six."])
    embedder.embed_question("When does the gate open?")

    assert library.texts == ["passage: The gate opens at six.", "query: When does the gate open?"]
    assert library.loads == [True]


def test_nothing_to_embed_loads_no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    library = install(monkeypatch, Library())

    assert E5Embedder().embed([]) == []
    assert library.loads == []
