"""An index in a database of its own, for a model that is not the one of the product.

Vectors of different models never share a table. The database is next to the real one and has
the same migrations, label rules and texts.
"""

import tempfile
from pathlib import Path

from psycopg import sql

from copilot.config import MigrationSettings
from copilot.database import connect_as_admin
from copilot.embeddings import Embedder
from copilot.exported_files import ExportedFiles
from copilot.ingest import ingest
from copilot.migrate import apply_migrations, bootstrap, copy_label_rules
from copilot.permissions import Permissions
from evaluation import minilm
from larkfield.export import export
from larkfield.load import Larkfield

NAIVE_DATABASE = "naive_baseline"


def own_index(
    database: str,
    dimension: int,
    embedder: Embedder,
    larkfield: Larkfield,
    permissions: Permissions,
) -> MigrationSettings:
    """Create the database, or bring it up to date. Unchanged texts are not embedded again."""
    settings = MigrationSettings(db_name=database)
    with connect_as_admin(MigrationSettings()) as connection:
        found = connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", (database,))
        if found.fetchone() is None:
            connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
    bootstrap(settings)
    apply_migrations(settings)
    with connect_as_admin(settings) as connection, tempfile.TemporaryDirectory() as folder:
        copy_label_rules(connection, permissions)
        if connection.execute("SELECT 1 FROM kb.chunks LIMIT 1").fetchone() is None:
            connection.execute(
                sql.SQL("ALTER TABLE kb.chunks ALTER embedding TYPE vector({})").format(
                    sql.Literal(dimension)
                )
            )
        export(larkfield, Path(folder), for_ingest=True)
        ingest(connection, ExportedFiles(Path(folder)), embedder)
    return settings


def naive_index(
    larkfield: Larkfield, permissions: Permissions, embedder: Embedder
) -> MigrationSettings:
    """The index of the naive baseline, which keeps its first model."""
    return own_index(NAIVE_DATABASE, minilm.DIMENSION, embedder, larkfield, permissions)
