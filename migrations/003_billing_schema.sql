CREATE TABLE user_quotas (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    quota_type TEXT NOT NULL CHECK (length(trim(quota_type)) > 0),
    allocation INTEGER NOT NULL DEFAULT 0
        CHECK (typeof(allocation) = 'integer' AND allocation >= 0),
    current_usage INTEGER NOT NULL DEFAULT 0
        CHECK (typeof(current_usage) = 'integer' AND current_usage >= 0),
    reset_at TEXT,
    PRIMARY KEY (user_id, quota_type)
);

-- Store hour boundaries in UTC, using SQLite's CURRENT_TIMESTAMP format.
CREATE TABLE hourly_usage (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    hour_timestamp TEXT NOT NULL CHECK (
        strftime('%Y-%m-%d %H:00:00', hour_timestamp, '+0 seconds') IS hour_timestamp
    ),
    total_tokens INTEGER NOT NULL CHECK (typeof(total_tokens) = 'integer' AND total_tokens >= 0),
    total_requests INTEGER NOT NULL CHECK (typeof(total_requests) = 'integer' AND total_requests >= 0),
    models_used TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(models_used) AND json_type(models_used) = 'array'),
    PRIMARY KEY (user_id, hour_timestamp)
);
CREATE INDEX hourly_usage_by_time ON hourly_usage(hour_timestamp, user_id);

CREATE TABLE billing_alerts (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    alert_type TEXT NOT NULL CHECK (length(trim(alert_type)) > 0),
    threshold_percent INTEGER NOT NULL CHECK (
        typeof(threshold_percent) = 'integer' AND threshold_percent BETWEEN 0 AND 100
    ),
    triggered_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at TEXT
);
CREATE INDEX billing_alerts_by_user ON billing_alerts(user_id, resolved_at, triggered_at);

-- No implicit spending allowance or guessed reset date for existing accounts.
INSERT INTO user_quotas(user_id, quota_type) SELECT id, 'tokens' FROM users;

INSERT INTO hourly_usage(user_id, hour_timestamp, total_tokens, total_requests, models_used)
SELECT user_id, strftime('%Y-%m-%d %H:00:00', timestamp),
       sum(tokens_used), count(*), json_group_array(DISTINCT model)
FROM usage_logs
GROUP BY user_id, strftime('%Y-%m-%d %H:00:00', timestamp);
