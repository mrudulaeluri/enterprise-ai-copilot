"""Watches what each role can find, and how long a change takes until search shows it.

Every test text carries a mark, a word that exists nowhere else. The watcher searches as each role
again and again, and asks for everything that the role may read. So a text that is missing is
really not there, and not only further down in the list.

Two rules apply to each mark all the time, and not only while something is timed:

- Only the roles that may read it before or after the change that is under way may see it.
- When it has left for a role, that role may not see it again.
"""

import asyncio
import math
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field


def stopwatch() -> float:
    """The raw clock of the hardware.

    time.monotonic() is corrected towards the right time of day and ran 0.4% too slowly here.
    """
    return time.clock_gettime(time.CLOCK_MONOTONIC_RAW)


MARK = re.compile(r"zq[0-9a-f]{12}")

GOAL_SECONDS = 300.0
PERIOD_SECONDS = 0.4  # from the start of one round of searches to the next
GIVE_UP_SECONDS = 600.0
HOLD_SECONDS = 5.0  # how long a result has to stay right before the clock is believed


@dataclass(frozen=True, slots=True)
class View:
    """What a role finds at one moment: each mark with the folder or channel it is shown in."""

    marks: Mapping[str, str]
    documents: int
    conversations: int
    left_out: tuple[str, ...]


type Look = Callable[[str], Awaitable[View]]


@dataclass(frozen=True, slots=True, kw_only=True)
class Expected:
    """What search has to show after a change, and who may find it."""

    before: frozenset[str]  # the roles that could read it
    after: frozenset[str]  # the roles that may read it now
    shows: frozenset[str] = frozenset()  # marks that have to be found by these roles
    hides: frozenset[str] = frozenset()  # marks that nobody may find any more
    place: str | None = None  # where the marks have to be, if that has changed

    def is_right(self, role: str, view: View) -> bool:
        if role not in self.after:
            return not any(mark in view.marks for mark in self.shows | self.hides)
        return not any(mark in view.marks for mark in self.hides) and all(
            mark in view.marks and self.place in (None, view.marks[mark]) for mark in self.shows
        )

    def group(self, role: str) -> str:
        """finds: the role gets the new state. loses: it may not find it any more."""
        if role in self.after and self.shows:
            return "finds"
        return "loses" if role in self.before else "never"


@dataclass(slots=True)
class Try:
    phase: str
    source: str
    kind: str
    at: float  # seconds since the start of the run
    since_comparison: float | None  # seconds since the last comparison of the source began
    request_seconds: float = 0.0
    problem: str = ""  # why the change itself did not work
    groups: dict[str, str] = field(default_factory=dict)
    seconds: dict[str, float | None] = field(default_factory=dict)  # None: never right
    returns: int = 0  # how often a right result was wrong again before it stayed right
    since_start: dict[str, float | None] = field(default_factory=dict)  # after a stop

    @property
    def reached_goal(self) -> bool:
        times = [self.seconds[role] for role, group in self.groups.items() if group != "never"]
        return not self.problem and all(t is not None and t < GOAL_SECONDS for t in times)

    def slowest(self, group: str) -> float | None:
        """Over the roles of a group. Infinite if one of them never got the right result."""
        roles = [role for role, own in self.groups.items() if own == group]
        times = [self.seconds[role] for role in roles]
        return max((math.inf if t is None else t for t in times), default=None)


@dataclass(frozen=True, slots=True)
class Violation:
    at: float
    source: str
    role: str
    what: str


class Watcher:
    def __init__(
        self,
        look: Look,
        roles: Iterable[str],
        clock: Callable[[], float] = stopwatch,
        period: float = PERIOD_SECONDS,
    ) -> None:
        self._look = look
        self.roles = tuple(roles)
        self._clock = clock
        self._period = period
        self.started = clock()
        self.views: dict[str, View] = {}
        self.violations: list[Violation] = []
        self.searches: Counter[str] = Counter()
        self.longest_gap = 0.0
        self.long_gaps: list[tuple[float, str, float]] = []  # time, role, seconds
        # Whenever the sources change that search leaves out, with the time.
        self.left_out: list[tuple[float, tuple[str, ...]]] = []
        self._asked: dict[str, float] = {}
        self._may: dict[str, set[str]] = {}  # the roles that may see a mark right now
        self._source: dict[str, str] = {}
        self._reported: set[tuple[str, str]] = set()
        self._new_views = asyncio.Condition()

    def allow(self, source: str, marks: Iterable[str], roles: Iterable[str]) -> None:
        for mark in marks:
            self._source[mark] = source
            self._may.setdefault(mark, set()).update(roles)

    def forbid(self, marks: Iterable[str], role: str) -> None:
        for mark in marks:
            self._may[mark].discard(role)
            self._reported.discard((mark, role))

    async def run(self) -> None:
        while True:
            begun = self._clock()
            await asyncio.gather(*(self._ask(role) for role in self.roles))
            async with self._new_views:
                self._new_views.notify_all()
            await asyncio.sleep(max(self._period - (self._clock() - begun), 0))

    async def _ask(self, role: str) -> None:
        view = await self._look(role)
        now = self._clock()
        gap = now - self._asked.get(role, now)
        self.longest_gap = max(self.longest_gap, gap)
        if gap > 1:
            self.long_gaps.append((round(now - self.started, 1), role, round(gap, 2)))
        self._asked[role] = now
        self.searches[role] += 1
        self.views[role] = view
        if role == self.roles[0] and (
            view.left_out != (self.left_out[-1][1] if self.left_out else ())
        ):
            self.left_out.append((round(now - self.started, 1), view.left_out))
        for mark in view.marks:
            # A mark of an earlier run would be unknown. Nobody may see that either.
            if role not in self._may.get(mark, ()) and (mark, role) not in self._reported:
                self._reported.add((mark, role))
                source = self._source.get(mark, "unknown")
                self.violations.append(
                    Violation(now - self.started, source, role, "found a text without access")
                )

    async def next_round(self) -> None:
        async with self._new_views, asyncio.timeout(30):  # Otherwise the watcher has died.
            await self._new_views.wait()

    async def wait_for(self, condition: Callable[[], bool], limit: float) -> bool:
        ends = self._clock() + limit
        while True:
            await self.next_round()
            if condition():
                return True
            if self._clock() > ends:
                return False

    def asked(self, role: str) -> float:
        return self._asked[role]


async def measure(
    watcher: Watcher,
    entry: Try,
    expected: Expected,
    change: Callable[[], None],
    clock: Callable[[], float] = stopwatch,
    give_up: float = GIVE_UP_SECONDS,
    hold: float = HOLD_SECONDS,
) -> float | None:
    """Make a change and time it for every role, from the moment the source has confirmed it.

    Returns that moment, or None if the source did not confirm it.
    """
    marks = expected.shows | expected.hides
    entry.groups = {role: expected.group(role) for role in watcher.roles}
    watcher.allow(entry.source, expected.hides, expected.before)
    # Old readers are allowed until they have lost the text, which is what is being timed.
    watcher.allow(entry.source, expected.shows, expected.before | expected.after)

    def make_change() -> tuple[float, float]:
        asked = clock()
        change()
        return asked, clock()

    try:
        asked, confirmed = await asyncio.to_thread(make_change)
    except Exception as error:
        # Only the kind of error, because its text could name something.
        entry.problem = type(error).__name__
        entry.seconds = dict.fromkeys(watcher.roles)
        return None
    entry.request_seconds = confirmed - asked
    right_since: dict[str, float] = {}
    while True:
        await watcher.next_round()
        for role in watcher.roles:
            if watcher.asked(role) < confirmed:
                continue
            if not expected.is_right(role, watcher.views[role]):
                entry.returns += right_since.pop(role, None) is not None
            else:
                right_since.setdefault(role, watcher.asked(role))
        now = clock()
        if len(right_since) == len(watcher.roles) and now - max(right_since.values()) >= hold:
            break
        if now - confirmed > give_up:
            break
    entry.seconds = {
        role: right_since[role] - confirmed if role in right_since else None
        for role in watcher.roles
    }
    for role in right_since:
        watcher.forbid(expected.hides, role)
        if role not in expected.after:
            watcher.forbid(marks, role)
    return confirmed


@dataclass(frozen=True, slots=True)
class Summary:
    tries: int
    failures: int
    median: float
    p95: float
    slowest: float


def summarize(times: Iterable[float]) -> Summary:
    """The p95 is the time of a real try, the nearest one from above. inf stands for never."""
    ordered = sorted(times)
    if not ordered:
        raise ValueError("there is nothing to summarize")
    middle = len(ordered) // 2
    odd = len(ordered) % 2
    return Summary(
        tries=len(ordered),
        failures=sum(not t < GOAL_SECONDS for t in ordered),
        median=ordered[middle] if odd else (ordered[middle - 1] + ordered[middle]) / 2,
        p95=ordered[math.ceil(0.95 * len(ordered)) - 1],
        slowest=ordered[-1],
    )
