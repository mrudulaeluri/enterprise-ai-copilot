"""Add the passwords that are missing in .env, with random values.

Run with: python -m copilot.env_file <file>

It shows only the names of what it added, never a value. Everything that the file has already stays
as it is, also if it is wrong. An entry with a name and nothing behind it counts as missing.
"""

import os
import re
import secrets
import sys
import tempfile
from pathlib import Path

# Passwords without a default, because a well-known one would be the same on every computer.
NAMES = ("COPILOT_DB_ORDERS_SUPPORT_PASSWORD", "COPILOT_DB_ORDERS_MANAGER_PASSWORD")


def add_missing(path: Path, names: tuple[str, ...] = NAMES) -> list[str]:
    """Returns the names of the entries that were added."""
    path = path.resolve()  # Otherwise a link would be replaced by a file.
    text = path.read_bytes().decode("utf-8")
    added = []
    for name in names:
        entry = re.compile(rf"^([ \t]*(?:export[ \t]+)?{name}[ \t]*=)(.*)$", re.MULTILINE)
        found = entry.findall(text)
        if any(value.split("#")[0].strip(" \t\r\"'") for _, value in found):
            continue
        value = secrets.token_urlsafe(32)
        if found:
            text = entry.sub(rf"\g<1>{value}", text)
        else:
            text += ("" if not text or text.endswith("\n") else "\n") + f"{name}={value}\n"
        added.append(name)
    if added:
        _replace(path, text)
    return added


def _replace(path: Path, text: str) -> None:
    """In one step, so that a crash never leaves half a file. The new one has the same rights."""
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".env.")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(text.encode("utf-8"))
        Path(temporary).chmod(path.stat().st_mode & 0o777)
        Path(temporary).replace(path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python -m copilot.env_file <file>")
        return 2
    for name in add_missing(Path(sys.argv[1])):
        print(f"Added {name} with a random value")
    return 0


if __name__ == "__main__":
    sys.exit(main())
