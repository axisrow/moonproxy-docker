import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.run_migration import MIGRATIONS, ROOT, migrate
from services.quotas import consume_quota, get_quota


class BillingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "billing.db"
        legacy = self.path.parent / "legacy"
        legacy.mkdir()
        for name in ("001_initial_schema.sql", "002_schema_migrations.sql"):
            shutil.copy(MIGRATIONS / name, legacy)
        migrate(self.path, legacy)
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys = ON")
        with self.db:
            self.db.executescript("""
                INSERT INTO users(id, username, bearer_token, zai_api_key) VALUES
                    (1, 'a', 'ref:a', 'ref:a'), (2, 'b', 'ref:b', 'ref:b');
                INSERT INTO usage_logs(user_id, timestamp, model, tokens_used, request_type) VALUES
                    (1, '2025-01-01 23:11:00', 'x', 2, 'test'),
                    (1, '2025-01-01 23:12:00', 'x', 3, 'test'),
                    (1, '2025-01-02 00:01:00', 'y', 4, 'test'),
                    (2, '2025-01-01 23:11:00', 'z', 8, 'test');
            """)

    def cli(self, name):
        subprocess.run([sys.executable, ROOT / "scripts" / name, "--db", self.path], check=True)

    def test_upgrade_and_repeat(self):
        self.cli("run_migration.py")
        self.cli("run_migration.py")
        self.assertEqual(self.db.execute("SELECT * FROM daily_usage_aggregate ORDER BY 1,2").fetchall(),
                         [(1, '2025-01-01', 5, 2), (1, '2025-01-02', 4, 1), (2, '2025-01-01', 8, 1)])
        self.assertEqual(self.db.execute(
            "SELECT user_id,total_tokens,total_requests FROM user_usage_summary ORDER BY 1"
        ).fetchall(), [(1, 9, 3), (2, 8, 1)])
        self.assertEqual(self.db.execute(
            "SELECT models_used FROM hourly_usage WHERE user_id=1 ORDER BY hour_timestamp"
        ).fetchall(), [('["x"]',), ('["y"]',)])
        self.assertEqual(self.db.execute("SELECT count(*) FROM usage_logs").fetchone(), (4,))

    def test_seed_and_debit(self):
        migrate(self.path)
        self.assertEqual(get_quota(self.db, 1, 'tokens'), (0, 0, None))
        with self.db:
            self.db.execute("UPDATE user_quotas SET allocation=5 WHERE user_id=1")
            self.db.execute("INSERT INTO users(username,bearer_token,zai_api_key) VALUES ('c','ref:c','ref:c')")
            self.assertTrue(consume_quota(self.db, 1, 'tokens', 4))
        self.cli("seed_quotas.py")
        self.cli("seed_quotas.py")
        self.assertEqual(get_quota(self.db, 3, 'tokens'), (0, 0, None))
        for user, amount in [(1, 2), (2, 1), (1, -1), (1, True), (True, 1), (99, 1)]:
            self.assertFalse(consume_quota(self.db, user, 'tokens', amount))
        self.db.execute("UPDATE users SET is_active=0 WHERE id=1")
        self.assertFalse(consume_quota(self.db, 1, 'tokens', 1))
        self.assertEqual(get_quota(self.db, 1, 'tokens'), (5, 4, None))

    def test_constraints(self):
        migrate(self.path)
        for sql in [
            "INSERT INTO user_quotas(user_id,quota_type) VALUES(99,'tokens')",
            "INSERT INTO hourly_usage VALUES(99,'2025-01-01 01:00:00',1,1,'[]')",
            "INSERT INTO billing_alerts(user_id,alert_type,threshold_percent) VALUES(99,'warn',80)",
            "UPDATE hourly_usage SET models_used='{}'",
            "UPDATE hourly_usage SET hour_timestamp='2025-01-01 01:01:00'",
            "UPDATE user_quotas SET allocation=-1",
        ]:
            with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(sql)

    def test_invalid_history_rolls_back(self):
        with self.db:
            self.db.execute("UPDATE usage_logs SET timestamp='invalid'")
        with self.assertRaises(sqlite3.IntegrityError):
            migrate(self.path)
        self.assertEqual(self.db.execute("SELECT count(*) FROM schema_migrations").fetchone(), (2,))
        self.assertIsNone(self.db.execute("SELECT name FROM sqlite_master WHERE name='user_quotas'").fetchone())
