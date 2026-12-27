"""Documents that come back every week, month or quarter, such as dispatch notes.

A series is a YAML file with a calendar and, for each section, a pool of paragraphs.
Every issue takes different paragraphs from the pools and different words for their
[[slots]]. A paragraph is used in at most three issues, and never before the facts in
it were known or while an earlier value was still correct.
"""

import random
from calendar import monthrange
from collections import Counter
from collections.abc import Iterator, Mapping
from datetime import date, timedelta
from importlib.resources.abc import Traversable
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from copilot.strict_yaml import parse_yaml
from larkfield.content import ContentError, Document, Renderer, fill_slots
from larkfield.known_from import first_day_known

MAXIMUM_USES = 3
# How many random combinations of paragraphs are compared for each issue.
_DRAFTS = 300

type Text = Annotated[str, Field(min_length=1)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Section(_Model):
    heading: Text
    pool: Annotated[tuple[Text, ...], Field(min_length=1)]


class _Series(_Model):
    first_id: Annotated[str, Field(pattern=r"^DOC-[A-Z]{3}-\d{3}$")]
    title: Text
    type: Text
    folder: Text
    label: Text
    authors: Annotated[tuple[Text, ...], Field(min_length=1)]
    first: date
    every: Literal["week", "two weeks", "month", "second Friday", "quarter"]
    count: int
    # Words for one slot, one per issue, instead of a random choice.
    per_issue: Mapping[str, tuple[Text, ...]] = {}
    slots: Mapping[str, tuple[Text, ...]] = {}
    sections: tuple[_Section, ...]


def recurring_documents(root: Traversable, renderer: Renderer) -> Iterator[Document]:
    """All issues of all series."""
    paths = sorted(root.joinpath("recurring").iterdir(), key=lambda path: path.name)
    for path in paths:
        series = _Series.model_validate(parse_yaml(path.read_text(encoding="utf-8")))
        try:
            yield from _issues(series, renderer)
        except ContentError as error:
            raise ContentError(f"{path.name}: {error}") from error


def _issues(series: _Series, renderer: Renderer) -> Iterator[Document]:
    rng = random.Random(series.first_id)  # noqa: S311 (repeatable text, not security)
    paragraphs = _Paragraphs(series.sections, rng)
    prefix, first_number = series.first_id.rsplit("-", 1)
    for index in range(series.count):
        day = _date_of_issue(series, index)
        words = {
            **_calendar_words(day),
            **{name: values[index % len(values)] for name, values in series.per_issue.items()},
        }
        chosen = zip(series.sections, paragraphs.choose(day), strict=True)
        template = "\n\n".join(f"## {section.heading}\n\n{text}" for section, text in chosen)
        body = fill_slots(template, words, series.slots, rng)
        yield Document(
            id=f"{prefix}-{int(first_number) + index:03}",
            title=fill_slots(series.title, words, {}, rng),
            type=series.type,
            folder=series.folder,
            label=series.label,
            author=series.authors[index % len(series.authors)],
            created=day,
            updated=day,
            superseded_by=None,
            content=renderer.render(body.strip() + "\n", day),
        )


class _Paragraphs:
    """Chooses paragraphs so that each issue differs as much as possible from all others."""

    def __init__(self, sections: tuple[_Section, ...], rng: random.Random) -> None:
        self._sections = sections
        self._rng = rng
        self._uses: Counter[str] = Counter()
        self._issues: list[set[str]] = []

    def choose(self, day: date) -> list[str]:
        """One paragraph for each section of the issue of that day."""
        pools = []
        for section in self._sections:
            pool = [
                text
                for text in section.pool
                if self._uses[text] < MAXIMUM_USES and first_day_known(text) <= day
            ]
            if not pool:
                raise ContentError(f"no paragraph left for {section.heading!r} on {day}")
            pools.append(pool)
        drafts = [[self._rng.choice(pool) for pool in pools] for _ in range(_DRAFTS)]
        best = min(drafts, key=self._repetition)
        self._uses.update(best)
        self._issues.append(set(best))
        return best

    def _repetition(self, draft: list[str]) -> tuple[int, int]:
        """The largest overlap with an earlier issue, then how worn the paragraphs are."""
        shared = max((len(issue.intersection(draft)) for issue in self._issues), default=0)
        return shared, sum(self._uses[text] ** 2 for text in draft)


def _date_of_issue(series: _Series, index: int) -> date:
    if series.every == "week":
        return series.first + timedelta(weeks=index)
    if series.every == "two weeks":
        return series.first + timedelta(weeks=2 * index)
    months = series.first.month - 1 + index * (3 if series.every == "quarter" else 1)
    year, month = series.first.year + months // 12, months % 12 + 1
    if series.every == "second Friday":
        return date(year, month, 8 + (4 - date(year, month, 1).weekday()) % 7)
    return date(year, month, min(series.first.day, monthrange(year, month)[1]))


def _calendar_words(day: date) -> dict[str, str]:
    """The date in the forms that titles and texts need."""
    last_month = day.replace(day=1) - timedelta(days=1)
    quarter = (last_month.month - 1) // 3
    return {
        "date": f"{day:%B} {day.day}, {day.year}",
        "month": f"{day:%B} {day.year}",
        "last_month": f"{last_month:%B} {last_month.year}",
        "last_month_name": f"{last_month:%B}",
        "last_month_key": f"{last_month:%Y-%m}",
        "last_quarter": f"{['first', 'second', 'third', 'fourth'][quarter]} quarter "
        f"of {last_month.year}",
        "last_quarter_key": f"{last_month.year}-Q{quarter + 1}",
        "season": ["winter", "spring", "summer", "autumn"][day.month % 12 // 3],
    }
