"""Upload Larkfield's documents to Google Drive as Google Docs.

Run with: make drive-seed

It signs in as the uploader, and Google only lets this app see what it has created itself.
Every folder and document carries a key as a file property. A second run finds them by this
key, wherever they are now, and only creates what is missing. Nothing that is finished is
changed, and nothing is ever deleted.

The date of the last change needs extra care. Google ignores it while it turns Markdown into a
Google Doc, and may still overwrite it some seconds later. So every new document carries a mark.
After the upload its date is set, and the mark only goes when a later look finds the right date.
A run that was stopped is continued in the same way.

The access label and the recorded facts of a document stay out of Drive.
"""

import logging
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from datetime import time as day_time
from typing import Any

from copilot.config import DriveSettings
from copilot.drive.api import DOCUMENT, FOLDER, Drive, DriveError, DriveFile
from copilot.drive.folders import TopFolders, save_top_folders
from copilot.drive.markdown import join_wrapped_lines
from copilot.drive.source import AUTHOR, STATUS, http_client
from copilot.drive.tokens import SignInError, UploaderTokens, read_json, text_field
from copilot.log_ids import log_without_ids
from copilot.permissions import load_permissions
from larkfield.content import Document
from larkfield.export import external_id
from larkfield.load import check_larkfield_content, load_larkfield

logger = logging.getLogger(__name__)

ROOT_NAME = "Larkfield Logistics"
KEY = "larkfield_key"
UNFINISHED = "larkfield_unfinished"
_WAITS = (2, 5, 10, 20, 40)  # seconds, after a request without a clear answer


class SeedError(Exception):
    """Something in Drive is not as this program left it, so it does not go on."""


@dataclass(slots=True)
class SeedReport:
    created: int = 0
    existing: int = 0
    in_trash: list[str] = field(default_factory=list)


class Seeder:
    def __init__(self, drive: Drive, sleep: Callable[[float], None] = time.sleep) -> None:
        self._drive = drive
        self._sleep = sleep
        self._known: dict[str, DriveFile] = {}
        self.report = SeedReport()

    def seed(self, documents: tuple[Document, ...], reader: str) -> TopFolders:
        """Create what is missing, and share the root folder with the reader."""
        self._known = self._find_created()
        root = self._folder("folder:", ROOT_NAME, None)
        labels = _top_folder_labels(documents)
        tops = {name: self._folder(f"folder:{name}", name, root) for name in labels}
        top_folders = TopFolders(root, {tops[name]: label for name, label in labels.items()})
        folders = dict(tops)
        for path in sorted({document.folder for document in documents}):
            top, _, rest = path.partition("/")
            if rest:
                folders[path] = self._folder(f"folder:{path}", rest, tops[top])
        for number, document in enumerate(documents, 1):
            self._create(
                external_id(document.id),
                document_metadata(document, folders[document.folder]),
                join_wrapped_lines(document.body) + "\n",
            )
            if number % 25 == 0:
                logger.info("%d of %d documents are in Drive", number, len(documents))
        self._set_dates(documents)
        # Last, so the reader never sees a folder that is still being filled.
        if reader.casefold() not in self._drive.readers(root):
            try:
                self._drive.share_with_reader(root, reader)
            except DriveError as error:
                if error.reason != "appNotAuthorizedToChild":
                    raise
                raise SeedError(
                    "everything is uploaded, but Google does not let this app share the folder. "
                    f'Share it by hand: open "{ROOT_NAME}" in Drive, choose Share, enter the '
                    "client_email from drive-reader.json as a Viewer, and switch off Notify people"
                ) from None
        return top_folders

    def _set_dates(self, documents: tuple[Document, ...]) -> None:
        """Set the date of each document that carries the mark, until all of them are right."""
        dates = {external_id(document.id): _midnight(document.updated) for document in documents}
        for wait in (*_WAITS, None):
            created = self._find_created()
            marked = {key: created[key] for key in dates.keys() & created.keys()}
            marked = {key: file for key, file in marked.items() if UNFINISHED in file.properties}
            if not marked:
                return
            logger.info("Setting the dates of %d documents", len(marked))
            for key, file in marked.items():
                metadata: dict[str, Any] = {"modifiedTime": dates[key]}
                if file.modified == datetime.fromisoformat(dates[key]):
                    metadata["properties"] = {UNFINISHED: None}  # This removes the mark.
                self._drive.update(file.id, metadata)
            if wait is not None:
                self._sleep(wait)
        raise SeedError("Google keeps changing the dates of some documents")

    def _find_created(self) -> dict[str, DriveFile]:
        """What earlier runs have created, by its key. Files in the trash are included."""
        found = [file for file in self._drive.list_files() if KEY in file.properties]
        counts = Counter(file.properties[KEY] for file in found)
        if any(n > 1 for n in counts.values()):
            raise SeedError(f"{sum(n > 1 for n in counts.values())} items exist more than once")
        return {file.properties[KEY]: file for file in found}

    def _folder(self, key: str, name: str, parent: str | None) -> str:
        metadata: dict[str, Any] = {"name": name, "mimeType": FOLDER, "properties": {KEY: key}}
        if parent is not None:
            metadata["parents"] = [parent]
        folder = self._create(key, metadata, None)
        if folder.trashed:
            raise SeedError(f"the folder {name} is in the trash, restore it there")
        return folder.id

    def _create(self, key: str, metadata: Mapping[str, Any], markdown: str | None) -> DriveFile:
        if key in self._known:
            self.report.existing += 1
            if self._known[key].trashed:
                self.report.in_trash.append(key)
            return self._known[key]
        for wait in (*_WAITS, None):
            try:
                self._known[key] = self._drive.create(metadata, markdown)
            except DriveError as error:
                if not error.may_have_worked or wait is None:
                    raise
                # It may exist already. Look for it before trying again.
                logger.warning("%s, looking for the file in %d seconds", error, wait)
                self._sleep(wait)
                self._known = self._find_created()
                if key not in self._known:
                    continue
            self.report.created += 1
            return self._known[key]
        raise AssertionError("unreachable")


def document_metadata(document: Document, folder: str) -> dict[str, Any]:
    """What Drive gets to know about a document."""
    return {
        "name": document.title,
        "mimeType": DOCUMENT,
        "parents": [folder],
        "createdTime": _midnight(document.created),
        "properties": {
            KEY: external_id(document.id),
            AUTHOR: document.author,
            STATUS: "superseded" if document.superseded_by else "active",
            UNFINISHED: "yes",
        },
    }


def _midnight(day: date) -> str:
    return datetime.combine(day, day_time(), UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _top_folder_labels(documents: tuple[Document, ...]) -> dict[str, str]:
    """The label of each top folder. Every document in it must have the same one."""
    pairs = {(document.folder.split("/")[0], document.label) for document in documents}
    labels = dict(sorted(pairs))
    if len(labels) != len(pairs):
        raise SeedError("a top folder holds documents with different labels")
    return labels


def main() -> int:
    settings = DriveSettings()
    log_without_ids(logging.INFO, "%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    larkfield = load_larkfield()
    if check_larkfield_content(larkfield, load_permissions()):
        print("The documents have problems, run: uv run python -m larkfield.check")
        return 1
    try:
        with http_client() as http:
            tokens = UploaderTokens(http, settings.uploader_file, settings.uploader_token_file)
            reader = text_field(
                read_json(settings.reader_file), "client_email", settings.reader_file
            )
            seeder = Seeder(Drive(http, tokens))
            folders = seeder.seed(larkfield.content.documents, reader)
    except (DriveError, SeedError, SignInError) as error:
        print(f"Stopped: {error}")
        print("Run the command again to continue.")
        return 1
    save_top_folders(settings.folders_file, folders)
    report = seeder.report
    print(f"{report.created} created, {report.existing} were there already")
    if report.in_trash:
        print(f"{len(report.in_trash)} of them are in the trash and were left there")
    print(f"The folder IDs are in {settings.folders_file.name}, next to the credentials")
    return 0


if __name__ == "__main__":
    sys.exit(main())
