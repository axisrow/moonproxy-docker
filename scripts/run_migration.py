"""Apply trusted, numbered SQLite migrations in a single transaction."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "migrations"
HISTORY = "002_schema_migrations.sql"


def apply_sql(db, path):
    # executescript would implicitly commit the migration transaction.
    statement = ""
    for char in path.read_text(encoding="utf-8"):
        statement += char
        if char == ";" and sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""
    if statement.strip():
        db.execute(statement)


def migrate(database, folder=MIGRATIONS):
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")
        # Bootstrap the ledger before consulting it for the first time.
        db.execute((folder / HISTORY).read_text(encoding="utf-8"))
        applied = {row[0] for row in db.execute("SELECT filename FROM schema_migrations")}
        for path in sorted(folder.glob("[0-9][0-9][0-9]_*.sql")):
            if path.name in applied:
                continue
            if path.name != HISTORY:
                apply_sql(db, path)
            db.execute("INSERT INTO schema_migrations (filename) VALUES (?)", (path.name,))
        # Enabling enforcement does not validate rows written by other connections.
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise sqlite3.IntegrityError("foreign key violation, migration rolled back")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "moonproxy.db")
    migrate(parser.parse_args().db)
