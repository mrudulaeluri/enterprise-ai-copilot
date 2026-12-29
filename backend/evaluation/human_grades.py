"""The grades that a person gave, exactly as they were given.

Save them with: python -m evaluation.human_grades < grades.txt
For the 30 golden replies: python -m evaluation.human_grades baseline < grades.txt

The text comes from the grading page. Saved grades are never changed or replaced.
"""

import re
import sys
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict

from evaluation.baseline_items import FOLDER, BaselineFile
from evaluation.judging_items import AnyFile, ItemFile
from evaluation.questions import data_directory

_GRADE = re.compile(r"\b(\d\d)([yn?])([yn?-])(?=\s|$)")
_NOTE = re.compile(r"^note (\d\d) (.+)$")


class GradesError(ValueError):
    """The text is not a complete set of grades for these items."""


class Grade(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int
    correct: bool
    # None for a reply without claims, where there was nothing to ask.
    backed: bool | None
    note: str | None = None


class HumanGrades(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    items_checksum: str
    grades: tuple[Grade, ...]

    @classmethod
    def load(cls, directory: Traversable | None = None) -> Self:
        root = directory or data_directory().joinpath("judging")
        return cls.model_validate_json(root.joinpath("grades.json").read_text(encoding="utf-8"))


class Discussed(BaseModel):
    """The items whose grades are not fully independent, because they were discussed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    note: str
    items: tuple[int, ...]

    @classmethod
    def load(cls, directory: Traversable | None = None) -> Self:
        root = directory or data_directory().joinpath("judging")
        return cls.model_validate_json(root.joinpath("discussed.json").read_text(encoding="utf-8"))


class Correction(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int
    backed: bool
    reason: str


class Corrections(BaseModel):
    """Grades that the person changed before any judge ran, kept apart from the originals."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    note: str
    corrections: tuple[Correction, ...]

    @classmethod
    def load(cls, directory: Traversable | None = None) -> Self:
        root = directory or data_directory().joinpath("judging")
        text = root.joinpath("corrections.json").read_text(encoding="utf-8")
        return cls.model_validate_json(text)

    def apply(self, grades: HumanGrades) -> HumanGrades:
        """A corrected copy. The original stays as it is."""
        changed = {correction.number: correction.backed for correction in self.corrections}
        for grade in grades.grades:
            if grade.number in changed and grade.backed in (None, changed[grade.number]):
                raise GradesError(f"the correction of item {grade.number} changes nothing")
        return grades.model_copy(
            update={
                "grades": tuple(
                    g.model_copy(update={"backed": changed.get(g.number, g.backed)})
                    for g in grades.grades
                )
            }
        )


def parse(text: str, file: AnyFile) -> HumanGrades:
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if not lines or lines[-1] != "end":
        raise GradesError("the text is not complete, the last line has to be: end")
    if lines[0] != f"grades {file.checksum[:12]}":
        raise GradesError("these grades belong to other items")
    notes: dict[int, str] = {}
    found: dict[int, tuple[str, str]] = {}
    for line in lines[1:-1]:
        if note := _NOTE.match(line):
            notes[int(note[1])] = note[2]
            continue
        for match in _GRADE.finditer(line):
            if int(match[1]) in found:
                raise GradesError(f"item {match[1]} is graded twice")
            found[int(match[1])] = (match[2], match[3])
    grades = []
    for item in file.items:
        correct, backed = found.get(item.number, ("?", "?"))
        if "?" in (correct, backed) or (backed == "-") != (not item.reply.claims):
            raise GradesError(f"item {item.number:02} is not graded")
        grades.append(
            Grade(
                number=item.number,
                correct=correct == "y",
                backed=None if backed == "-" else backed == "y",
                note=notes.get(item.number),
            )
        )
    if len(found) != len(file.items):
        raise GradesError(f"expected {len(file.items)} grades, found {len(found)}")
    return HumanGrades(items_checksum=file.checksum, grades=tuple(grades))


def main() -> int:
    baseline = sys.argv[1:] == ["baseline"]
    folder = FOLDER if baseline else "judging"
    path = Path(str(data_directory().joinpath(folder, "grades.json")))
    if path.exists():
        print(f"REFUSED: {path} exists, and grades are never replaced")
        return 1
    try:
        file: AnyFile = BaselineFile.load() if baseline else ItemFile.load()
        grades = parse(sys.stdin.read(), file)
    except GradesError as error:
        print(f"REFUSED: {error}")
        return 1
    path.write_text(grades.model_dump_json(indent=1) + "\n", encoding="utf-8")
    print(f"Saved {len(grades.grades)} grades to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
