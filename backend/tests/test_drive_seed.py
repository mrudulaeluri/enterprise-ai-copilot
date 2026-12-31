"""Tests for the upload to Drive and for the comparison with the originals."""

import json
from pathlib import Path

import httpx2
import pytest
from fake_drive import FakeDrive, error

from copilot.config import DriveSettings
from copilot.drive import tokens
from copilot.drive.api import FOLDER, DriveError
from copilot.drive.source import DriveSource
from larkfield import drive_seed
from larkfield.content import Document
from larkfield.drive_compare import compare
from larkfield.drive_seed import KEY, ROOT_NAME, UNFINISHED, Seeder, SeedError
from larkfield.load import Larkfield

READER = "reader@example.com"


@pytest.fixture
def google() -> FakeDrive:
    google = FakeDrive()
    google.items.clear()
    return google


@pytest.fixture(scope="module")
def some(larkfield: Larkfield) -> tuple[Document, ...]:
    """Two documents of each label, and one that was superseded."""
    documents = larkfield.content.documents
    chosen = [
        document
        for label in sorted({document.label for document in documents})
        for document in [d for d in documents if d.label == label][:2]
    ]
    old = next(d for d in documents if d.superseded_by and d not in chosen)
    return (*chosen, old)


def count_words(text: str) -> int:
    return len(text.split())


def test_everything_comes_back_as_it_was(google: FakeDrive, larkfield: Larkfield) -> None:
    """The whole way: upload, Google's own way of writing, the labels and the comparison."""
    documents = larkfield.content.documents
    seeder = Seeder(google.drive(), lambda _: None)

    folders = seeder.seed(documents, READER)

    result = compare(documents, DriveSource(google.drive(), folders).documents(), count_words, 200)
    assert result.differences == []
    assert (result.identical + result.joined, result.different) == (len(documents), 0)
    assert result.equal_chunks == result.chunks > len(documents)


def test_drive_gets_the_metadata_but_no_label_and_no_fact(
    google: FakeDrive, larkfield: Larkfield
) -> None:
    documents = larkfield.content.documents
    Seeder(google.drive(), lambda _: None).seed(documents, READER)

    facts = {fact.id for fact in larkfield.data.facts}
    labels = {document.label for document in documents}
    for item in google.items.values():
        if item.mime_type == FOLDER:
            assert set(item.properties) == {KEY}
            continue
        assert set(item.properties) == {KEY, "author", "status"}
        words = " ".join(item.properties.values())
        assert not labels & set(words.split()) and "DOC-" not in words
    sent = " ".join(request.content.decode() for request in google.requests)
    assert not [name for name in facts if name in sent]


def test_only_the_root_is_shared_and_without_an_email(
    google: FakeDrive, some: tuple[Document, ...]
) -> None:
    folders = Seeder(google.drive(), lambda _: None).seed(some, READER)
    Seeder(google.drive(), lambda _: None).seed(some, READER.upper())

    assert google.items[folders.root].name == ROOT_NAME
    shared = {name: entries for name, entries in google.permissions.items() if entries}
    assert shared == {folders.root: [{"type": "user", "role": "reader", "emailAddress": READER}]}


def test_folder_that_google_does_not_share_can_be_shared_by_hand(
    google: FakeDrive, some: tuple[Document, ...]
) -> None:
    google.refuses_to_share = True
    with pytest.raises(SeedError, match="Share it by hand"):
        Seeder(google.drive(), lambda _: None).seed(some, READER)
    [root] = [item.id for item in google.items.values() if item.name == ROOT_NAME]
    google.permissions[root] = [{"type": "user", "role": "reader", "emailAddress": READER}]
    writes = google.count("POST ")

    assert Seeder(google.drive(), lambda _: None).seed(some, READER).root == root

    assert google.count("POST ") == writes


def test_second_run_creates_nothing(google: FakeDrive, some: tuple[Document, ...]) -> None:
    first = Seeder(google.drive(), lambda _: None).seed(some, READER)
    google.move(next(i.id for i in google.items.values() if i.mime_type != FOLDER), first.root)
    writes = google.count("POST ")
    seeder = Seeder(google.drive(), lambda _: None)

    assert seeder.seed(some, READER) == first

    assert google.count("POST ") == writes
    assert (seeder.report.created, seeder.report.existing) == (0, len(google.items))


def test_run_continues_after_a_stop(google: FakeDrive, some: tuple[Document, ...]) -> None:
    google.fail(
        "POST https://www.googleapis.com/upload", error(403, "storageQuotaExceeded"), skip=4
    )
    with pytest.raises(DriveError, match="storageQuotaExceeded"):
        Seeder(google.drive(), lambda _: None).seed(some, READER)
    before = len(google.items)

    seeder = Seeder(google.drive(), lambda _: None)
    seeder.seed(some, READER)

    keys = [item.properties[KEY] for item in google.items.values()]
    assert len(keys) == len(set(keys)) == before + seeder.report.created
    assert sum(item.mime_type != FOLDER for item in google.items.values()) == len(some)


def test_stop_before_the_dates_are_right(google: FakeDrive, some: tuple[Document, ...]) -> None:
    """The next run goes on, and a finished document that somebody has edited stays."""
    google.fail("PATCH ", error(403, "storageQuotaExceeded"), skip=len(some) + 3)
    with pytest.raises(DriveError):
        Seeder(google.drive(), lambda _: None).seed(some, READER)
    texts = [item for item in google.items.values() if item.mime_type != FOLDER]
    edited = next(item for item in texts if UNFINISHED not in item.properties)
    google.edit(edited.id, "Somebody has edited a finished document.")
    when = edited.modified

    folders = Seeder(google.drive(), lambda _: None).seed(some, READER)

    assert not [item for item in google.items.values() if UNFINISHED in item.properties]
    assert (edited.text, edited.modified) == ("Somebody has edited a finished document.", when)
    result = compare(some, DriveSource(google.drive(), folders).documents(), count_words, 200)
    assert result.different == 1


def test_date_that_google_overwrites_is_set_again(
    google: FakeDrive, some: tuple[Document, ...]
) -> None:
    google.overwrites_dates = 4

    folders = Seeder(google.drive(), lambda _: None).seed(some, READER)

    result = compare(some, DriveSource(google.drive(), folders).documents(), count_words, 200)
    assert result.differences == []
    assert not [item for item in google.items.values() if UNFINISHED in item.properties]

    google.overwrites_dates = 1000
    item = next(item for item in google.items.values() if item.mime_type != FOLDER)
    google.edit(item.id, item.text)
    item.properties[UNFINISHED] = "yes"
    with pytest.raises(SeedError, match="dates"):
        Seeder(google.drive(), lambda _: None).seed(some, READER)


@pytest.mark.parametrize("happened", [True, False])
def test_create_without_a_clear_answer_never_makes_two(
    google: FakeDrive, some: tuple[Document, ...], happened: bool
) -> None:
    """The connection broke, and the document may or may not exist."""
    broken: list[httpx2.Request] = []

    def fault(request: httpx2.Request) -> Exception | None:
        if "/upload/" in str(request.url) and len(broken) < 2:
            broken.append(request)
            if happened:
                google._create(request)
            return httpx2.ReadTimeout("slow")
        return None

    google.faults.append(fault)
    waits: list[float] = []

    Seeder(google.drive(), waits.append).seed(some, READER)

    documents = [item.name for item in google.items.values() if item.mime_type != FOLDER]
    assert sorted(documents) == sorted(document.title for document in some)
    assert waits[:2] == ([2, 2] if happened else [2, 5])


def test_rate_limit_only_slows_the_upload_down(
    google: FakeDrive, some: tuple[Document, ...]
) -> None:
    google.fail("/upload/", error(403, "userRateLimitExceeded"), times=3)
    drive = google.drive()

    Seeder(drive, lambda _: None).seed(some, READER)

    assert [int(wait) for wait in google.waits] == [1, 2, 4]


def test_files_of_others_are_left_alone(google: FakeDrive, some: tuple[Document, ...]) -> None:
    google.add_folder("mine", ROOT_NAME, None)
    google.add("note", "mine", "My own note", some[0].title)

    folders = Seeder(google.drive(), lambda _: None).seed(some, READER)

    assert folders.root != "mine"
    assert google.items["note"].version == 2 and google.items["mine"].version == 2
    changed = [request.url.path for request in google.requests if request.method == "PATCH"]
    assert len(changed) == 2 * len(some)
    assert {request.method for request in google.requests} == {"GET", "POST", "PATCH"}
    assert not [path for path in changed if path.endswith(("/mine", "/note"))]


def test_trash_and_duplicates_are_not_repaired(
    google: FakeDrive, some: tuple[Document, ...]
) -> None:
    folders = Seeder(google.drive(), lambda _: None).seed(some, READER)
    text = next(item for item in google.items.values() if item.mime_type != FOLDER)
    google.trash(text.id)
    seeder = Seeder(google.drive(), lambda _: None)
    seeder.seed(some, READER)
    assert (seeder.report.created, len(seeder.report.in_trash)) == (0, 1)

    google.trash(folders.root)
    with pytest.raises(SeedError, match="trash"):
        Seeder(google.drive(), lambda _: None).seed(some, READER)
    google.trash(folders.root, False)
    google.add("copy", None, "", properties=dict(text.properties))
    with pytest.raises(SeedError, match="more than once"):
        Seeder(google.drive(), lambda _: None).seed(some, READER)


def test_every_difference_is_named(google: FakeDrive, some: tuple[Document, ...]) -> None:
    folders = Seeder(google.drive(), lambda _: None).seed(some, READER)
    items = [item for item in google.items.values() if item.mime_type != FOLDER]
    items[0].text = items[0].text.replace(" ", " really ", 1)
    items[1].properties["author"] = "Somebody Else"
    items[2].name = "New title"
    items[3].trashed = True

    result = compare(some, DriveSource(google.drive(), folders).documents(), count_words, 200)

    assert result.different == 4
    assert len(result.differences) == 5  # The new title is missing once and extra once.
    text = "\n".join(result.differences)
    for part in ("the text differs", "Somebody Else", "New title: only in Drive", "found 0 times"):
        assert part in text


def test_command_saves_the_folders(
    google: FakeDrive,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(drive_seed, "http_client", google.client)
    assert drive_seed.main() == 1
    assert "make drive-login" in capsys.readouterr().out

    settings = DriveSettings()
    tokens.write_private(settings.uploader_token_file, {"refresh_token": "r"})
    client = {"installed": {"client_id": "c", "client_secret": "s"}}
    settings.uploader_file.write_text(json.dumps(client), encoding="utf-8")
    settings.reader_file.write_text(json.dumps({"client_email": READER}), encoding="utf-8")

    assert drive_seed.main() == 0

    output = capsys.readouterr().out
    assert "were there already" in output and READER not in output
    saved = json.loads(settings.folders_file.read_text(encoding="utf-8"))
    names = {google.items[f["id"]].name.lower(): f["label"] for f in saved["folders"]}
    assert names == {label: label for label in names} and len(names) == 7
