"""Add missing zero-allocation token quotas to an existing migrated database."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path


def seed_quotas(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("""
            INSERT INTO user_quotas(user_id, quota_type)
            SELECT id, 'tokens' FROM users WHERE true
            ON CONFLICT(user_id, quota_type) DO NOTHING
        """)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    seed_quotas(parser.parse_args().db)
