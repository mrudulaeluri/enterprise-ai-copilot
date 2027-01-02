"""The checked answer as its reader sees it, in plain text.

Every line about the check is written by our own code. Values, titles and names come from sources,
so they are cleaned like the answer itself.
"""

from copilot.agent.safe_text import safe_text
from copilot.answers import Outcome, Passage
from copilot.verifier.disagreement import Disagreement, Side
from copilot.verifier.verify import CheckedAnswer, CheckState

NOT_CHECKED = (
    "This answer could not be checked against its sources. Please open them before you rely on it."
)
NO_ANSWER = "I don't know. Nothing that I may read for you answers this."
CLOSEST = "The closest sources are:"
DISAGREE = "The sources disagree about this. Please ask one of the authors which is right:"


def as_reader_sees_it(checked: CheckedAnswer, domain: str) -> str:
    def clean(text: str) -> str:
        return " ".join(safe_text(text, domain).split())

    def source(passage: Passage) -> str:
        by = f", {passage.author}" if passage.author else ""
        return clean(f"{passage.title}{by}, {passage.day}")

    def side(found: Side) -> str:
        by = f", {found.author}" if found.author else ""
        return f"    {clean(found.value)}: {clean(f'{found.title}{by}, {found.day}')}"

    lines = [NOT_CHECKED, ""] if checked.state is CheckState.NOT_CHECKED else []
    if checked.outcome is not Outcome.ANSWERED:
        lines.append(NO_ANSWER)
        if checked.closest:
            lines += [CLOSEST, *(f"- {source(passage)}" for passage in checked.closest)]
        return "\n".join(lines)
    by_claim: dict[int, Disagreement] = {found.claim: found for found in checked.disagreements}
    titles = {passage.number: source(passage) for passage in checked.draft.passages}
    used: dict[int, None] = {}
    told: set[tuple[str, str]] = set()  # the same two values can belong to several claims
    for number, claim in enumerate(checked.claims, 1):
        known = [c.number for c in claim.citations if c.chunk_id]
        used |= dict.fromkeys(known)
        lines.append(f"- {clean(claim.text)} [{', '.join(map(str, known))}]")
        if number in by_claim:
            mine, *others = by_claim[number].sides
            is_new = mine.value not in {value for value, _ in told}
            if is_new or not told.issuperset((other.value, other.title) for other in others):
                lines += [f"  {DISAGREE}", *map(side, (mine, *others))]
            told |= {(found.value, found.title) for found in (mine, *others)}
    lines += ["", "Sources:", *(f"{number}. {titles[number]}" for number in used)]
    return "\n".join(lines)
