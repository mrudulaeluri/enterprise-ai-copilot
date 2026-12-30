"""Brings the Markdown of Google Docs back to the way our documents are written.

Google writes the same text a little differently. Each rule below undoes one such habit, and
nothing else is touched, so a real difference in the words stays visible.
"""

import re

# Raise this when a change to the rules below should read every text again.
MARKDOWN_VERSION = 1

_ANCHOR = re.compile(r"[ \t]*\{#[\w.-]+\}[ \t]*$")
_HEADING = re.compile(r"^#{1,6}[ \t]")
_BULLET = re.compile(r"^([ \t]*)[*+][ \t]+")
_NUMBER = re.compile(r"^([ \t]*)(\d+)\.[ \t]+")
_TABLE_LINE = re.compile(r"^\|(?:[ \t]*:?-+:?[ \t]*\|)+$")
# [a@b.c](mailto:a@b.c), which Google makes out of a plain address.
_ADDRESS = re.compile(r"\[([^\]\s]+@[^\]\s]+)\]\(mailto:\1\)")
# [www.a.b](http://www.a.b), which it makes out of a plain web address.
_WEB_ADDRESS = re.compile(r"\[((?:https?://)?[^\]\s]+\.[^\]\s]+)\]\((?:https?://)?\1/?\)")
_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")


def from_google(markdown: str) -> str:
    """The text with the headings, lists and tables written our way."""
    lines: list[str] = []
    number = 0
    for raw in markdown.removeprefix("\ufeff").replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if _HEADING.match(line):
            line = _ANCHOR.sub("", line)
        line = _BULLET.sub(r"\1- ", line)
        numbered = _NUMBER.match(line)
        # Our lists repeat "1.", and Google counts. A number out of order stays as it is.
        if numbered and int(numbered[2]) == number + 1:
            number += 1
            line = f"{numbered[1]}1. {line[numbered.end() :]}"
        elif line:
            number = 0
        if line.startswith("|"):
            line = _table_line(line)
        line = _ESCAPE.sub(r"\1", _WEB_ADDRESS.sub(r"\1", _ADDRESS.sub(r"\1", line)))
        if line or (lines and lines[-1]):  # Several empty lines mean the same as one.
            lines.append(line)
    return "\n".join(lines).strip()


def _table_line(line: str) -> str:
    """One space around each cell, and three dashes below the head."""
    if _TABLE_LINE.match(line):
        return "|" + " --- |" * (line.count("|") - 1)
    cells = re.split(r"(?<!\\)\|", line)[1:-1]
    return "| " + " | ".join(cell.strip() for cell in cells) + " |"


def join_wrapped_lines(markdown: str) -> str:
    """One line per paragraph and list item.

    Our files break long lines, which means nothing in Markdown. A Google Doc has no place to
    keep such breaks, so they are lost there.
    """
    lines: list[str] = []
    for line in markdown.strip().split("\n"):
        before = lines[-1] if lines else ""
        if line and before and not _HEADING.match(before) and not _starts_block(line):
            lines[-1] = f"{before} {line.strip()}"
        else:
            lines.append(line)
    return "\n".join(lines)


def _starts_block(line: str) -> bool:
    if _HEADING.match(line) or line.startswith(("|", "- ")):
        return True
    # A sentence can go on with a number at the start of a line. Only "1." begins a list.
    return line.startswith("1. ")
