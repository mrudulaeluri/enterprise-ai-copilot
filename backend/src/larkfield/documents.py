"""Larkfield's documents: the ones written by hand and the ones of recurring types.

Hand-written documents are Markdown files with front matter, stored in one folder per
access label. Recurring documents are built by larkfield.recurring.
"""

from collections.abc import Iterator
from datetime import date
from importlib.resources.abc import Traversable
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from copilot.strict_yaml import parse_yaml
from larkfield.company import CompanyData, data_directory
from larkfield.content import ContentError, Document, Renderer
from larkfield.order_figures import order_figures
from larkfield.orders import OrderData
from larkfield.recurring import recurring_documents


class _FrontMatter(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Annotated[str, Field(pattern=r"^DOC-[A-Z]{3}-\d{3}$")]
    title: Annotated[str, Field(min_length=1)]
    type: Annotated[str, Field(min_length=1)]
    folder: Annotated[str, Field(min_length=1)]
    label: Annotated[str, Field(min_length=1)]
    author: Annotated[str, Field(min_length=1)]
    created: date
    updated: date
    status: Literal["active", "superseded"] = "active"
    superseded_by: str | None = None


def load_documents(
    data: CompanyData, orders: OrderData, directory: Traversable | None = None
) -> tuple[Document, ...]:
    """Every document in the order of its ID."""
    root = directory or data_directory()
    renderer = Renderer(data, order_figures(orders))
    documents = [*_written(root, renderer), *recurring_documents(root, renderer)]
    return tuple(sorted(documents, key=lambda document: document.id))


def _written(root: Traversable, renderer: Renderer) -> Iterator[Document]:
    folders = sorted(root.joinpath("documents").iterdir(), key=lambda path: path.name)
    for folder in folders:
        for path in sorted(folder.iterdir(), key=lambda path: path.name):
            yield _read(path, folder.name, renderer)


def _read(path: Traversable, label: str, renderer: Renderer) -> Document:
    text = path.read_text(encoding="utf-8")
    start, separator, body = text.removeprefix("---\n").partition("\n---\n")
    if not text.startswith("---\n") or not separator:
        raise ContentError(f"{path.name}: the front matter is missing")
    head = _FrontMatter.model_validate(parse_yaml(start))
    if head.label != label:
        raise ContentError(f"{path.name}: labeled {head.label} but stored under {label}")
    if (head.status == "superseded") != (head.superseded_by is not None):
        raise ContentError(f"{path.name}: status and superseded_by do not fit together")
    return Document(
        id=head.id,
        title=head.title,
        type=head.type,
        folder=head.folder,
        label=head.label,
        author=head.author,
        created=head.created,
        updated=head.updated,
        superseded_by=head.superseded_by,
        content=renderer.render(body.strip() + "\n", head.updated),
    )
