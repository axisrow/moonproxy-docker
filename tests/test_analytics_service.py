"""Offline tests using only synthetic rows and prices."""

import sqlite3
import unittest
from datetime import UTC, datetime
from decimal import Decimal

from services import AnalyticsService


def clock():
    return datetime(2026, 8, 1, 12, tzinfo=UTC)


class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE users(id INTEGER PRIMARY KEY, is_active INTEGER);
            INSERT INTO users VALUES (1,1),(2,1),(3,0),(4,1);
            CREATE TABLE usage_logs(user_id INTEGER, timestamp TEXT, model TEXT,
                                    tokens_used INTEGER, request_type TEXT);
            CREATE INDEX usage_logs_user_id ON usage_logs(user_id);
            CREATE TABLE user_quotas(user_id INTEGER, quota_type TEXT,
                                     allocation INTEGER, current_usage INTEGER, reset_at TEXT);
            INSERT INTO user_quotas VALUES
                (1,'tokens',1000,800,'2026-08-05 00:00:00'),
                (1,'requests',1000,0,'2026-08-05 00:00:00'),
                (2,'tokens',1000,999,'2026-08-02 00:00:00');
        """)
        self.service = AnalyticsService(
            self.db, tenant_id=1, clock=clock,
            rates={("a", "input"): Decimal("0.5"), ("a", "output"): Decimal("2")},
        )
        self.log("2026-07-31 13:00:00", 9000, user=2, model="private")
        self.log("2026-07-31 13:00:00", 7000, user=3)

    def log(self, timestamp, tokens, user=1, model="a", kind="input"):
        self.db.execute("INSERT INTO usage_logs VALUES (?,?,?,?,?)",
                        (user, timestamp, model, tokens, kind))

    def test_scope_required(self):
        for kwargs in ({}, {"tenant_id": True}, {"tenant_id": 0}, {"aggregate": 1},
                       {"tenant_id": 1, "aggregate": True}):
            with self.assertRaises(ValueError):
                AnalyticsService(self.db, **kwargs)

    def test_tenant_boundary(self):
        for method, args in [
            (self.service.get_user_usage_history, (7,)),
            (self.service.predict_quota_exhaustion, ()),
            (self.service.generate_cost_report, ("week",)),
            (self.service.detect_usage_anomalies, ()),
        ]:
            with self.assertRaises(PermissionError):
                method(2, *args)
            for invalid in [True, 1.0, "1", "1 OR 1=1", 2**63]:
                with self.assertRaises(ValueError):
                    method(invalid, *args)
        with self.assertRaises(PermissionError):
            self.service.get_aggregate_stats()

    def test_inactive_or_missing(self):
        for user in (3, 99):
            with self.assertRaises(PermissionError):
                AnalyticsService(self.db, tenant_id=user).get_user_usage_history(user)

    def test_revocation(self):
        self.service.get_user_usage_history(1)
        self.db.execute("UPDATE users SET is_active=0 WHERE id=1")
        with self.assertRaises(PermissionError):
            self.service.get_user_usage_history(1)

    def test_daily_boundaries(self):
        self.log("2026-07-29 23:59:59", 5)
        self.log("2026-07-30 00:00:00", 10)
        self.log("2026-07-30T12:00:00Z", 20)
        self.log("2026-08-01 12:00:00", 40)
        self.log("2026-08-01 12:00:01", 80)
        self.assertEqual(self.service.get_user_usage_history(1, 3), [
            {"date": "2026-07-30", "tokens": 30, "requests": 2},
            {"date": "2026-07-31", "tokens": 0, "requests": 0},
            {"date": "2026-08-01", "tokens": 40, "requests": 1},
        ])

    def test_invalid_days(self):
        for days in (0, 367, True, 1.5):
            with self.assertRaises(ValueError):
                self.service.get_user_usage_history(1, days)

    def test_cost(self):
        self.log("2026-07-31 12:00:00", 100)
        self.log("2026-07-31 12:00:01", 1)
        self.log("2026-07-31 12:00:02", 2)
        self.log("2026-08-01 10:00:00", 1000000, kind="output")
        report = self.service.generate_cost_report(1, "day")
        self.assertEqual(report["total_usd"], "2.0000015")
        self.assertEqual(report["items"][0], {
            "model": "a", "request_type": "input", "tokens": 3,
            "requests": 2, "usd": "0.0000015",
        })
        self.assertEqual(self.service.generate_cost_report(1, "week")["total_usd"],
                         "2.0000515")

    def test_unpriced_report_fails(self):
        self.log("2026-07-31", 1)
        self.log("2026-07-31", 1, kind="combined")
        with self.assertRaises(ValueError):
            self.service.generate_cost_report(1, "month")
        with self.assertRaises(ValueError):
            self.service.generate_cost_report(1, "year")

    def test_bad_rate(self):
        for rate in (Decimal("-1"), Decimal("NaN"), Decimal("Infinity"), 0.1):
            with self.assertRaises(ValueError):
                AnalyticsService(self.db, tenant_id=1, rates={("a", "input"): rate})

    def test_prediction(self):
        self.assertIsNone(self.service.predict_quota_exhaustion(1))
        self.log("2026-07-30", 100)
        self.assertIsNone(self.service.predict_quota_exhaustion(1))
        self.log("2026-07-31", 100)
        self.log("2026-08-01", 500)
        self.assertEqual(self.service.predict_quota_exhaustion(1),
                         "2026-08-03T12:00:00+00:00")
        self.db.execute("UPDATE user_quotas SET reset_at='2026-08-03T12:00:00Z'")
        self.assertIsNone(self.service.predict_quota_exhaustion(1))

    def test_exhausted_and_expired(self):
        self.db.execute("UPDATE user_quotas SET current_usage=allocation")
        self.assertEqual(self.service.predict_quota_exhaustion(1), clock().isoformat())
        self.db.execute("UPDATE user_quotas SET reset_at='2026-07-31'")
        self.assertIsNone(self.service.predict_quota_exhaustion(1))

    def test_anomaly(self):
        self.log("2026-07-31", 100)
        self.assertEqual(self.service.detect_usage_anomalies(1), [])
        for day in range(24, 31):
            self.log(f"2026-07-{day}", 10)
        self.assertEqual(self.service.detect_usage_anomalies(1), [
            {"date": "2026-07-31", "tokens": 100, "requests": 1,
             "mean": 10, "stddev": 0},
        ])

    def test_aggregate(self):
        admin = AnalyticsService(self.db, aggregate=True, clock=clock)
        self.log("2026-07-31", 50)
        self.log("2026-08-02", 200)
        self.assertEqual(admin.get_aggregate_stats(),
                         {"users": 3, "tokens": 9050, "requests": 2})
        with self.assertRaises(PermissionError):
            admin.get_user_usage_history(1)
