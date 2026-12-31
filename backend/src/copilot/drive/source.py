"""Google Drive as a source of documents."""

import logging
import time
from collections.abc import Callable, Iterator
from functools import cache
from typing import Final

import httpx2

from copilot.config import DriveSettings
from copilot.drive.api import Drive, DriveFile
from copilot.drive.folders import Place, TopFolders, find_place, load_top_folders
from copilot.drive.markdown import from_google
from copilot.drive.tokens import ServiceAccountTokens
from copilot.sources import SourceDocument, SourceMessage

logger = logging.getLogger(__name__)

SOURCE: Final = "drive"  # The name of this source in the index.

# Larkfield's employees are made up and have no Google accounts, so these are file properties.
AUTHOR, STATUS = "author", "status"


class DriveSource:
    """Reads every document that has a label, and the text of each one.

    Documents without a label are passed on without their text, and ingest refuses them.
    """

    def __init__(self, drive: Drive, folders: TopFolders) -> None:
        self._drive = drive
        self._folders = folders

    def documents(self) -> Iterator[SourceDocument]:
        listed = {file.id: file for file in self._drive.list_files("trashed = false")}

        @cache
        def folder(file_id: str) -> DriveFile | None:
            return listed.get(file_id) or self._drive.get(file_id)

        for file in listed.values():
            if file.is_folder:
                continue
            if not file.is_document:
                logger.warning("SKIPPED: file %s is a %s", file.id, file.mime_type)
                continue
            place = find_place(file, self._folders, folder)
            text = self._drive.export_markdown(file.id) if place.label else ""
            yield as_document(file, place, text)

    def messages(self) -> Iterator[SourceMessage]:
        return iter(())


def as_document(file: DriveFile, place: Place, markdown: str) -> SourceDocument:
    return SourceDocument(
        external_id=file.id,
        title=file.name,
        container=place.path,
        author=file.properties.get(AUTHOR) or file.owner or "Unknown",
        created_at=file.created,
        updated_at=file.modified,
        status="superseded" if file.properties.get(STATUS) == "superseded" else "active",
        text=from_google(markdown),
        label=place.label,
    )


def http_client(timeout: float = 60) -> httpx2.Client:
    """No redirects, because a redirect could carry an access token somewhere else."""
    return httpx2.Client(timeout=timeout, follow_redirects=False)


def open_reader(
    settings: DriveSettings, http: httpx2.Client, sleep: Callable[[float], None] = time.sleep
) -> tuple[Drive, TopFolders]:
    """Drive as the reader sees it, and the folders with their labels."""
    folders = load_top_folders(settings.folders_file)
    return Drive(http, ServiceAccountTokens(http, settings.reader_file), sleep), folders
