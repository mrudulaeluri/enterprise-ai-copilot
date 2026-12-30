"""The access label of a file in Drive.

The label comes from the top folder that the file is in, and from nothing else. A top folder is
known by its saved ID. Its name, the name of the file, its properties and special sharing of a
single file change nothing.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from copilot.drive.api import DriveFile
from copilot.drive.tokens import read_json, write_private
from copilot.permissions import load_permissions


class FolderError(ValueError):
    """The file with the folder IDs is missing or cannot be right."""


@dataclass(frozen=True, slots=True)
class TopFolders:
    root: str
    labels: dict[str, str]  # The label of each top folder, by the ID of the folder.

    def __post_init__(self) -> None:
        known = load_permissions().labels
        if sorted(self.labels.values()) != sorted(known):
            raise FolderError("every label needs exactly one top folder")
        if not self.root or not all(self.labels) or self.root in self.labels:
            raise FolderError("the root and the top folders need different IDs")


@dataclass(frozen=True, slots=True)
class Place:
    """Where a file is. label is None if nobody may find it, and problem says why."""

    label: str | None
    path: str = ""
    problem: str = ""


def find_place(
    file: DriveFile, folders: TopFolders, folder: Callable[[str], DriveFile | None]
) -> Place:
    """Walk from the file up to the root. Whatever is not clear on the way means no label.

    The way must end with one of the seven top folders directly in the root, and no second one
    may be on it. Otherwise two labels could claim the file.
    """
    names: list[str] = []
    way: list[str] = []
    current = file
    while True:
        if current.trashed:
            return Place(None, problem="is in the trash")
        if len(current.parents) != 1:
            return Place(None, problem="is outside of the root folder")
        [parent] = current.parents
        if parent == folders.root:
            root = folder(parent)
            if root is None or root.trashed:
                return Place(None, problem="is below a root folder that is gone")
            break
        above = folder(parent)
        if above is None or not above.is_folder or parent in way:
            return Place(None, problem="is in an unknown folder")
        way.append(parent)
        names.append(above.name)
        current = above
    if not way:
        return Place(None, problem="is directly in the root folder")
    claims = [folders.labels[name] for name in way if name in folders.labels]
    if way[-1] not in folders.labels:
        return Place(None, problem="is in a folder without a label")
    if len(claims) != 1:
        return Place(None, problem="is below more than one top folder")
    return Place(claims[0], "/".join(reversed(names)))


def load_top_folders(path: Path) -> TopFolders:
    if not path.exists():
        raise FolderError(f"{path.name} is missing, run: make drive-seed")
    content = read_json(path)
    root, folders = content.get("root"), content.get("folders")
    if not isinstance(root, str) or not isinstance(folders, list):
        raise FolderError(f"{path.name} is not a list of folders")
    try:
        labels = {str(item["id"]): str(item["label"]) for item in folders}
    except (KeyError, TypeError):
        raise FolderError(f"{path.name} is not a list of folders") from None
    if len(labels) != len(folders):
        raise FolderError(f"{path.name} has a folder twice")
    return TopFolders(root, labels)


def save_top_folders(path: Path, folders: TopFolders) -> None:
    listed = [{"id": name, "label": label} for name, label in folders.labels.items()]
    write_private(path, {"root": folders.root, "folders": listed})
