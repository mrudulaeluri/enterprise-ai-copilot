"""Tests for how the embedding model is loaded, with a made up library."""

import sys
from types import ModuleType, SimpleNamespace

import pytest

from copilot.embeddings import MAX_TOKENS, REVISION, MiniLmEmbedder


def install(monkeypatch: pytest.MonkeyPatch, *, has_local_copy: bool) -> list[bool]:
    """Replace the library, and return a list of the loads: whether each was local only."""
    loads: list[bool] = []

    def load(name: str, *, revision: str, device: str, local_files_only: bool) -> SimpleNamespace:
        assert revision == REVISION
        loads.append(local_files_only)
        if local_files_only and not has_local_copy:
            raise OSError("no local copy")
        return SimpleNamespace(max_seq_length=MAX_TOKENS)

    library = ModuleType("sentence_transformers")
    library.SentenceTransformer = load  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", library)
    return loads


def test_local_copy_is_used_without_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    loads = install(monkeypatch, has_local_copy=True)

    assert MiniLmEmbedder()._transformer.max_seq_length == MAX_TOKENS
    assert loads == [True]


def test_model_is_downloaded_if_there_is_no_local_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    loads = install(monkeypatch, has_local_copy=False)

    assert MiniLmEmbedder()._transformer.max_seq_length == MAX_TOKENS
    assert loads == [True, False]
