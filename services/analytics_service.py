"""Offline, read-only analytics for the SQLite contracts in #3 and #9.

Use a dedicated connection per request. Callers must supply the authenticated
user ID, never a route parameter, as tenant_id. Aggregate access requires a
separate privileged instance. No cached query results survive a request.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import accumulate
from statistics import linear_regression, mean, pstdev


def _user_id(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError("expected a positive SQLite user ID")
    return value


def _timestamp(value):
    return value.strftime("%Y-%m-%d %H:%M:%S")


class AnalyticsService:
    """Supply approved Z.ai USD per million tokens by (model, request_type).

    Rate values are Decimal. Only map a request type when the log identifies
    an unambiguous price class. A combined token count cannot be priced as
    input or output. Missing prices abort the entire report.
    """

    def __init__(self, db, *, tenant_id=None, aggregate=False, rates=None,
                 clock=lambda: datetime.now(UTC)):
        if aggregate is True and tenant_id is None:
            self._tenant = None
        elif aggregate is False and tenant_id is not None:
            self._tenant = _user_id(tenant_id)
        else:
            raise ValueError("choose a single tenant or aggregate access")
        self._db = db
        self._clock = clock
        self._rates = dict(rates or {})
        for rate in self._rates.values():
            if not isinstance(rate, Decimal) or not rate.is_finite() or rate < 0:
                raise ValueError("invalid USD rate")

    def _now(self):
        now = self._clock()
        if now.utcoffset() is None:
            raise ValueError("clock must include timezone")
        return now.astimezone(UTC).replace(microsecond=0)

    def _authorize(self, user_id):
        if _user_id(user_id) != self._tenant or not self._db.execute(
            "SELECT 1 FROM users WHERE id = ? AND is_active = 1", (user_id,)
        ).fetchone():
            raise PermissionError("usage unavailable")

    def _daily(self, user_id, days, end):
        """UTC calendar days up to an exclusive upper bound, zero filled."""
        start = (end - timedelta(seconds=1)).date() - timedelta(days=days - 1)
        rows = self._db.execute(
            """
            SELECT date(l.timestamp), sum(l.tokens_used), count(*)
              FROM usage_logs l JOIN users u ON u.id = l.user_id
             WHERE l.user_id = ? AND u.is_active = 1
               AND datetime(l.timestamp) >= ? AND datetime(l.timestamp) < ?
             GROUP BY date(l.timestamp)
            """,
            (user_id, start.isoformat() + " 00:00:00", _timestamp(end)),
        )
        totals = {day: (tokens, requests) for day, tokens, requests in rows}
        history = []
        for offset in range(days):
            day = (start + timedelta(days=offset)).isoformat()
            tokens, requests = totals.get(day, (0, 0))
            history.append({"date": day, "tokens": tokens, "requests": requests})
        return history

    def get_user_usage_history(self, user_id, days=30):
        """Return 1–366 daily buckets including today's partial UTC day."""
        self._authorize(user_id)
        if type(days) is not int or not 1 <= days <= 366:
            raise ValueError("days must be an integer from 1 to 366")
        return self._daily(user_id, days, self._now() + timedelta(seconds=1))

    def predict_quota_exhaustion(self, user_id):
        """Fit cumulative tokens on complete UTC days. Do not extrapolate
        across a reset or estimate a trend with fewer than two observations.
        """
        self._authorize(user_id)
        now = self._now()
        quotas = self._db.execute(
            """
            SELECT q.allocation, q.current_usage, datetime(q.reset_at)
              FROM user_quotas q JOIN users u ON u.id = q.user_id
             WHERE q.user_id = ? AND u.is_active = 1 AND q.quota_type = 'tokens'
            """,
            (user_id,),
        ).fetchall()
        if len(quotas) != 1:
            return None
        allocation, used, reset = quotas[0]
        if (type(allocation) is not int or type(used) is not int
                or allocation <= 0 or used < 0 or not reset or reset <= _timestamp(now)):
            return None
        if used >= allocation:
            return now.isoformat()

        midnight = now.replace(hour=0, minute=0, second=0)
        history = self._daily(user_id, 30, midnight)
        # Exclude leading days before the first recorded observation.
        first = next((i for i, row in enumerate(history) if row["requests"]), 30)
        if sum(row["requests"] > 0 for row in history) < 2:
            return None
        cumulative = list(accumulate((row["tokens"] for row in history[first:]), initial=0))
        slope = linear_regression(range(len(cumulative)), cumulative).slope
        if slope <= 0:
            return None
        days = (allocation - used) / slope
        remaining = datetime.fromisoformat(reset).replace(tzinfo=UTC) - now
        if days >= remaining.total_seconds() / 86400:
            return None
        return (now + timedelta(days=days)).isoformat()

    def generate_cost_report(self, user_id, period):
        """Rolling day/week/month (1/7/30 days), through the current second."""
        self._authorize(user_id)
        days = {"day": 1, "week": 7, "month": 30}.get(period)
        if not days:
            raise ValueError("expected day, week or month")
        end = self._now() + timedelta(seconds=1)
        start = end - timedelta(days=days)
        rows = self._db.execute(
            """
            SELECT l.model, l.request_type, sum(l.tokens_used), count(*)
              FROM usage_logs l JOIN users u ON u.id = l.user_id
             WHERE l.user_id = ? AND u.is_active = 1
               AND datetime(l.timestamp) >= ? AND datetime(l.timestamp) < ?
             GROUP BY l.model, l.request_type ORDER BY l.model, l.request_type
            """,
            (user_id, _timestamp(start), _timestamp(end)),
        )
        total = Decimal(0)
        items = []
        for model, kind, tokens, requests in rows:
            rate = self._rates.get((model, kind))
            if rate is None:
                raise ValueError("missing Z.ai price class")
            cost = rate * tokens / 1_000_000
            total += cost
            items.append({"model": model, "request_type": kind, "tokens": tokens,
                          "requests": requests, "usd": format(cost, "f")})
        return {"period": period, "items": items, "total_usd": format(total, "f")}

    def detect_usage_anomalies(self, user_id):
        """Flag a spike on the last complete day above three baseline sigmas."""
        self._authorize(user_id)
        midnight = self._now().replace(hour=0, minute=0, second=0)
        history = self._daily(user_id, 29, midnight)
        first = next((i for i, row in enumerate(history) if row["requests"]), 29)
        baseline = [row["tokens"] for row in history[first:-1]]
        if len(baseline) < 7:
            return []
        average, deviation = mean(baseline), pstdev(baseline)
        latest = history[-1]
        if latest["tokens"] > average + 3 * deviation:
            return [{**latest, "mean": average, "stddev": deviation}]
        return []

    def get_aggregate_stats(self):
        """One query across active users, including users with no usage."""
        if self._tenant is not None:
            raise PermissionError("aggregate access required")
        users, tokens, requests = self._db.execute(
            """
            SELECT count(DISTINCT u.id), coalesce(sum(l.tokens_used), 0), count(l.user_id)
              FROM users u LEFT JOIN usage_logs l
                ON l.user_id = u.id AND datetime(l.timestamp) <= ?
             WHERE u.is_active = 1
            """,
            (_timestamp(self._now()),),
        ).fetchone()
        return {"users": users, "tokens": tokens, "requests": requests}
