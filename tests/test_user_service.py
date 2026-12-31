import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from services import UserService, get_db

try:
    from scripts.run_migration import migrate
except ModuleNotFoundError as error:
    if error.name not in ("scripts", "scripts.run_migration"):
        raise
    # Until #3 lands, model only the columns this service consumes.
    def migrate(path):
        path.touch()
        with get_db(path) as db:
            db.executescript("""
                CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE,
                    bearer_token TEXT UNIQUE, zai_api_key TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP, is_active INTEGER DEFAULT 1);
                CREATE TABLE usage_logs (user_id INTEGER REFERENCES users(id),
                    model TEXT, tokens_used INTEGER, request_type TEXT);
            """)


class UserServiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "users.db"
        migrate(self.path)
        self.service = UserService(self.path)
        self.a = self.service.create_user("alpha", "fixture-A", "ref:alpha")
        self.b = self.service.create_user("beta", "fixture-B", "ref:beta")

    def test_lookup_and_storage(self):
        self.assertEqual(self.service.get_user_by_token("bEaReR fixture-A"),
                         dict(id=self.a, username="alpha", zai_key_ref="ref:alpha"))
        with get_db(self.path) as db:
            stored = db.execute("SELECT bearer_token FROM users WHERE id=?", (self.a,)).fetchone()[0]
        self.assertRegex(stored, r"^ref:sha256_[0-9a-f]{64}$")
        self.assertIsNone(self.service.get_user_by_token("Bearer " + stored))
        self.assertEqual([set(u) for u in self.service.list_users()],
                         [{"id", "username", "created_at", "is_active"}] * 2)

    def test_invalid_headers(self):
        for value in (None, 42, "", "fixture-A", "Bearer ", "Basic fixture-A",
                      "Bearer fixture-A\n", "Bearer fixture-A x", "Bearer unknown"):
            with self.subTest(value=value):
                self.assertIsNone(self.service.get_user_by_token(value))
                self.assertFalse(self.service.log_usage(value, "test", 1, "chat"))

    def test_creation_errors(self):
        for name, token in (("alpha", "other"), ("other", "fixture-B")):
            with self.assertRaises(sqlite3.IntegrityError):
                self.service.create_user(name, token, "ref:test")
        for args in ((" ", "fixture", "ref:k"), ("test", "", "ref:k"), ("test", "x", "bad")):
            with self.assertRaises(ValueError):
                self.service.create_user(*args)
        self.assertEqual(len(self.service.list_users()), 2)

    def test_deactivation(self):
        self.assertFalse(self.service.deactivate_user(True))
        self.assertFalse(self.service.deactivate_user(999))
        self.assertTrue(self.service.deactivate_user(self.a))
        self.assertFalse(self.service.deactivate_user(self.a))
        self.assertIsNone(self.service.get_user_by_token("Bearer fixture-A"))
        self.assertFalse(self.service.log_usage("Bearer fixture-A", "test", 1, "chat"))
        self.assertEqual([u["is_active"] for u in self.service.list_users()], [0, 1])

    def test_malformed_legacy_reference(self):
        with get_db(self.path) as db:
            db.execute("PRAGMA ignore_check_constraints = ON")
            db.execute("UPDATE users SET zai_api_key = 'bad' WHERE id = ?", (self.a,))
        self.assertIsNone(self.service.get_user_by_token("Bearer fixture-A"))
        self.assertFalse(self.service.log_usage("Bearer fixture-A", "test", 1, "chat"))

    def test_invalid_usage(self):
        for count in (True, -1, 0.1, 2**63):
            with self.assertRaises(ValueError):
                self.service.log_usage("Bearer fixture-A", "test", count, "chat")

    def test_concurrent_tenants(self):
        def log(i):
            tenant = "AB"[i % 2]
            header = "Bearer fixture-" + tenant
            self.assertEqual(self.service.get_user_by_token(header)["id"], (self.a, self.b)[i % 2])
            return self.service.log_usage(header, tenant, i, "chat")

        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertTrue(all(pool.map(log, range(24))))
        with get_db(self.path) as db:
            rows = db.execute("SELECT user_id, model, tokens_used, request_type FROM usage_logs")
            self.assertCountEqual([tuple(row) for row in rows],
                                  [((self.a, self.b)[i % 2], "AB"[i % 2], i, "chat")
                                   for i in range(24)])

    def test_rollback_and_close(self):
        with self.assertRaises(RuntimeError), get_db(self.path) as db:
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            db.execute("UPDATE users SET is_active=0")
            raise RuntimeError()
        with self.assertRaises(sqlite3.ProgrammingError):
            db.execute("SELECT 1")
        self.assertEqual([u["is_active"] for u in self.service.list_users()], [1, 1])

    def test_missing_database(self):
        missing = self.path.with_name("missing.db")
        with self.assertRaises(sqlite3.OperationalError):
            UserService(missing).list_users()
        self.assertFalse(missing.exists())
