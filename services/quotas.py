"""Quota operations for a caller-supplied, authenticated user ID and transaction."""


def get_quota(db, user_id, quota_type):
    if type(user_id) is not int:
        return None
    return db.execute("""
        SELECT allocation, current_usage, reset_at FROM user_quotas
        WHERE user_id = ? AND quota_type = ?
    """, (user_id, quota_type)).fetchone()


def consume_quota(db, user_id, quota_type, amount):
    """Atomically debit an active user's quota. Missing or expired quotas deny use."""
    if type(user_id) is not int or type(amount) is not int or amount <= 0:
        return False
    return db.execute("""
        UPDATE user_quotas SET current_usage = current_usage + ?
        WHERE user_id = ? AND quota_type = ?
          AND allocation - current_usage >= ?
          AND (reset_at IS NULL OR datetime(reset_at) > CURRENT_TIMESTAMP)
          AND EXISTS (SELECT 1 FROM users WHERE id = user_id AND is_active = 1)
    """, (amount, user_id, quota_type, amount)).rowcount == 1
