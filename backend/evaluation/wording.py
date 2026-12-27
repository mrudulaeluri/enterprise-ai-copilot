"""How questions are compared with each other and with the texts that answer them."""

import re
from collections.abc import Iterable, Mapping
from itertools import combinations, pairwise


def _words(text: str) -> list[str]:
    return text.split()


_STOPWORDS = frozenset(
    _words(
        "a about after again all also always am an and any anyone anything are as ask at be"
        " because been before but by came can could did do does doesn doing don each ever every"
        " everything for from get gets give go goes going got had has have he her here him his how"
        " i if in into is isn it its just know last let like look make many may me mean might more"
        " most much must my need no not now of off on one only or other our out over people please"
        " put really right say says she should so some somebody someone something still such sure"
        " take tell than that the their them then there these they thing things this those to too"
        " up us use usually very want wants was way we well went were what when where which while"
        " who whole whom whose why will with without won would yet you your"
    )
)
_NUMBER = re.compile(r"\$?\d[\d,.:/%-]*")


def important_words(text: str) -> frozenset[str]:
    """The words that carry the meaning, without endings such as -s and -ing."""
    words = re.findall(r"[a-z]{2,}", text.casefold().replace("'", " "))
    return frozenset(_stem(word) for word in words if word not in _STOPWORDS)


def _stem(word: str) -> str:
    for ending in ("ing", "ies", "ed", "es", "s", "e", "y"):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word.removesuffix(ending)
    return word


def shared_words(question: str, source: str) -> float:
    """The part of the question's important words that also stand in the source."""
    words = important_words(question)
    return len(words & important_words(source)) / len(words) if words else 0.0


def has_run_of(words: int, question: str, text: str) -> bool:
    """Whether the question copies this many words in a row from the text."""
    return bool(_runs(question, words) & _runs(text, words))


def _runs(text: str, length: int) -> set[tuple[str, ...]]:
    words = re.findall(r"[a-z0-9$%.,'-]+", text.casefold())
    words = [word.strip(".,'") for word in words]
    return {tuple(words[i : i + length]) for i in range(len(words) - length + 1)}


def similar_questions(
    questions: Mapping[str, str], names: Iterable[str]
) -> list[tuple[float, str, str]]:
    """All pairs with their similarity from 0 to 1, the most similar first.

    Names and numbers are replaced by a mark first, so that two questions that only
    differ in a name count as the same. The score compares words and pairs of words.
    """
    longest_first = sorted(names, key=len, reverse=True)
    pattern = re.compile("|".join(map(re.escape, longest_first)), re.IGNORECASE)
    parts = {key: _parts(pattern.sub(" @ ", text)) for key, text in questions.items()}
    pairs = []
    for first, second in combinations(questions, 2):
        shared = len(parts[first] & parts[second])
        if shared:
            score = 2 * shared / (len(parts[first]) + len(parts[second]))
            pairs.append((score, first, second))
    return sorted(pairs, key=lambda pair: (-pair[0], pair[1], pair[2]))


def _parts(text: str) -> frozenset[tuple[str, ...]]:
    words = re.findall(r"[a-z@#]+", _NUMBER.sub(" # ", text.casefold()).replace("'", ""))
    return frozenset({(word,) for word in words} | set(pairwise(words)))
