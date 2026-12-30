"""Rules for the 240 questions of the final search test, and when one counts as found."""

from collections import Counter
from collections.abc import Iterator, Sequence

from copilot.search import SearchResult
from evaluation.passage_draw import (
    CONVERSATIONS,
    DOCUMENTS,
    PER_DOCUMENT,
    Passage,
    all_passages,
    contains,
    places_of_facts,
    used_facts,
)
from evaluation.question_checks import MAXIMUM_SIMILARITY, names_in, restricted_words
from evaluation.questions import PassageQuestion, PassageSource, QuestionSets
from evaluation.wording import has_run_of, similar_questions


class _WholeSections:
    """Stands in for an embedding model, so that no section is cut."""

    model = "none"
    max_tokens = 0

    def count_tokens(self, text: str) -> int:
        del text
        return 0

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        raise NotImplementedError

    def embed_question(self, question: str) -> list[float]:
        raise NotImplementedError


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def _states(source: PassageSource, detail: str, text: str) -> bool:
    return _plain(source.detail or detail) in _plain(text)


def rank_of_source(question: PassageQuestion, results: Sequence[SearchResult]) -> int | None:
    """The rank of the first result that states the detail and is one of the sources."""
    return next(
        (
            rank
            for rank, result in enumerate(results, 1)
            for source in question.sources
            if (result.document_id, result.heading) == (source.document, source.heading)
            and _states(source, question.detail, result.text)
        ),
        None,
    )


def check_final(sets: QuestionSets) -> list[str]:
    found = all_passages(sets.larkfield, _WholeSections())
    passages = {(p.document_id, p.heading): p for p in found}
    used = places_of_facts(sets, used_facts(sets))
    problems = [
        f"{question.id} {problem}"
        for question in sets.final
        for problem in _problems(sets, question, passages, used)
    ]
    expected = [f"FINL-{number:03}" for number in range(1, len(sets.final) + 1)]
    if [question.id for question in sets.final] != expected:
        problems.append("final: the IDs must be numbered without a gap")
    amounts = Counter((question.role, question.kind) for question in sets.final)
    for role in sets.permissions.roles:
        if (amounts[role, "document"], amounts[role, "slack"]) != (DOCUMENTS, CONVERSATIONS):
            problems.append(
                f"final: {role} needs {DOCUMENTS} documents and {CONVERSATIONS} in Slack"
            )
    drawn = Counter(question.sources[0].document for question in sets.final)
    problems += [
        f"final: more than {PER_DOCUMENT} questions about {document}"
        for document, amount in drawn.items()
        if amount > PER_DOCUMENT
    ]
    earlier = {q.id: q.question for questions in sets.questions.values() for q in questions}
    texts = {**earlier, **{q.id: q.question for q in sets.final}}
    problems += [
        f"{first} and {second} are too similar: {score:.2f}"
        for score, first, second in similar_questions(texts, names_in(sets))
        if score > MAXIMUM_SIMILARITY and not {first, second} <= earlier.keys()
    ]
    return problems


def _problems(
    sets: QuestionSets,
    question: PassageQuestion,
    passages: dict[tuple[str, str], Passage],
    used: set[tuple[str, str]],
) -> Iterator[str]:
    text = question.question
    if not text.isascii():
        yield "contains a character that is not on a plain keyboard"
    for word in restricted_words(sets, question.role, text):
        yield f"mentions '{word}', which the role {question.role} may not know"
    if _plain(question.detail) in _plain(text):
        yield "gives away its own answer"
    for number, source in enumerate(question.sources):
        passage = passages.get((source.document, source.heading))
        if passage is None:
            yield f"names a passage that does not exist: {source.document}, {source.heading}"
            continue
        if passage.status != "active" or not sets.permissions.can_read(
            question.role, passage.label
        ):
            yield f"has a source that the role may not use: {passage.title}"
        if passage.is_slack != (question.kind == "slack") and number == 0:
            yield "has the wrong kind"
        if not _states(source, question.detail, passage.text):
            yield f"has a source without its detail: {passage.title}, {passage.heading}"
        if number == 0 and contains(passage, used):
            yield "is about a passage with a fact of an earlier question"
        if has_run_of(5, text, passage.text):
            yield f"copies words from {passage.title}, {passage.heading}"
        for name in (passage.title, passage.heading):
            if name.casefold() in text.casefold():
                yield f"copies '{name}'"
