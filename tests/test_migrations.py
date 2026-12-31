import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from scripts.run_migration import MIGRATIONS, migrate


class MigrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.db"
        migrate(self.path)
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys = ON")

    def test_repeat_preserves_user_and_history(self):
        with self.db:
            self.db.execute("""INSERT INTO users (username, bearer_token, zai_api_key)
                               VALUES ('test', 'ref:token1', 'ref:key1')""")
        migrate(self.path)
        self.assertEqual(self.db.execute("SELECT username, is_active FROM users").fetchall(),
                         [('test', 1)])
        self.assertEqual(self.db.execute(
            "SELECT filename FROM schema_migrations ORDER BY filename").fetchall(),
            [('001_initial_schema.sql',), ('002_schema_migrations.sql',),
             ('003_billing_schema.sql',), ('004_add_views.sql',)])

    def test_references_and_unique_token(self):
        insert = "INSERT INTO users (username, bearer_token, zai_api_key) VALUES (?, ?, ?)"
        self.db.execute(insert, ('test', 'ref:t', 'ref:k'))
        for token, key in [('invalid', 'ref:k'), ('ref:b', 'invalid'),
                           ('ref:', 'ref:k'), ('ref:t', 'ref:k2')]:
            with self.subTest(token=token, key=key), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(insert, ('other', token, key))

    def test_usage_constraints(self):
        insert = """INSERT INTO usage_logs (user_id, model, tokens_used, request_type)
                    VALUES (42, 'synthetic', ?, 'test')"""
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(insert, (1,))
        self.db.execute("""INSERT INTO users (id, username, bearer_token, zai_api_key)
                           VALUES (42, 'test', 'ref:t', 'ref:k')""")
        self.db.execute(insert, (0,))
        for invalid in (-1, 0.1, 'bad'):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(insert, (invalid,))

    def test_indexed_lookups(self):
        for table, field in [('users', 'bearer_token'), ('usage_logs', 'user_id')]:
            plan = self.db.execute(
                f"EXPLAIN QUERY PLAN SELECT * FROM {table} WHERE {field} = ?", (1,))
            self.assertIn("SEARCH", plan.fetchone()[3])

    def test_existing_orphan_rolls_back_pending_migration(self):
        self.db.execute("PRAGMA foreign_keys = OFF")
        with self.db:
            self.db.execute("""INSERT INTO usage_logs (user_id, model, tokens_used, request_type)
                               VALUES (42, 'synthetic', 1, 'test')""")
        self.db.execute("PRAGMA foreign_keys = ON")
        folder = shutil.copytree(MIGRATIONS, self.path.parent / "migrations")
        (folder / "005_pending.sql").write_text("CREATE TABLE pending (id INTEGER);")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "foreign key"):
            migrate(self.path, folder)
        self.assertIsNone(self.db.execute(
            "SELECT name FROM sqlite_master WHERE name='pending'").fetchone())
        self.assertEqual(self.db.execute("SELECT count(*) FROM schema_migrations").fetchone(), (4,))
        self.assertEqual(self.db.execute("SELECT user_id FROM usage_logs").fetchall(), [(42,)])

    def test_failed_migration_rolls_back(self):
        folder = shutil.copytree(MIGRATIONS, self.path.parent / "migrations")
        (folder / '005_failure.sql').write_text(
            "CREATE TABLE partial (id INTEGER); INSERT INTO missing VALUES (1);")
        with self.assertRaisesRegex(sqlite3.OperationalError, "missing"):
            migrate(self.path, folder)
        self.assertIsNone(self.db.execute(
            "SELECT name FROM sqlite_master WHERE name='partial'").fetchone())
        self.assertEqual(self.db.execute("SELECT count(*) FROM schema_migrations").fetchone(), (4,))
