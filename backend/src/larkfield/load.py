"""Everything about Larkfield in one call: facts, orders, documents and messages."""

import hashlib
import json
from dataclasses import asdict, dataclass
from importlib.resources.abc import Traversable

from copilot.permissions import Permissions
from larkfield.company import CompanyData, load_company_data
from larkfield.content import Content
from larkfield.content_checks import check_content
from larkfield.documents import load_documents
from larkfield.orders import OrderData, generate
from larkfield.slack import load_slack
from larkfield.slack_checks import check_slack


@dataclass(frozen=True, slots=True)
class Larkfield:
    data: CompanyData
    orders: OrderData
    content: Content


def load_larkfield(directory: Traversable | None = None) -> Larkfield:
    """Load the data files and build all content. Nothing is validated yet."""
    data = load_company_data(directory)
    orders = generate(data)
    documents = load_documents(data, orders, directory)
    channels, messages = load_slack(data, directory)
    return Larkfield(data, orders, Content(documents, channels, messages))


def check_larkfield_content(larkfield: Larkfield, permissions: Permissions) -> list[str]:
    """Every problem in the documents and messages."""
    content, data = larkfield.content, larkfield.data
    return [
        *check_content(content, data, larkfield.orders, permissions),
        *check_slack(content, data, permissions),
    ]


def checksum(content: Content) -> str:
    """The same content always has the same checksum, down to the last recorded fact."""
    text = json.dumps(asdict(content), default=str, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()
