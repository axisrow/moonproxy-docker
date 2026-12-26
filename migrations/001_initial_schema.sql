-- Both credential columns hold opaque reference IDs only.
CREATE TABLE users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE CHECK (length(trim(username)) > 0),
    bearer_token TEXT NOT NULL UNIQUE
        CHECK (bearer_token GLOB 'ref:?*' AND substr(bearer_token, 5) NOT GLOB '*[^a-zA-Z0-9_-]*'),
    zai_api_key TEXT NOT NULL
        CHECK (zai_api_key GLOB 'ref:?*' AND substr(zai_api_key, 5) NOT GLOB '*[^a-zA-Z0-9_-]*'),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE usage_logs (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    timestamp TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    model TEXT NOT NULL,
    tokens_used INTEGER NOT NULL CHECK (typeof(tokens_used) = 'integer' AND tokens_used >= 0),
    request_type TEXT NOT NULL
);

CREATE INDEX usage_logs_user_id ON usage_logs(user_id);
