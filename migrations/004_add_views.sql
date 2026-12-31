CREATE VIEW user_usage_summary AS
SELECT u.id AS user_id,
       coalesce(sum(h.total_tokens), 0) AS total_tokens,
       coalesce(sum(h.total_requests), 0) AS total_requests,
       max(h.hour_timestamp) AS last_usage_hour
FROM users AS u
LEFT JOIN hourly_usage AS h ON h.user_id = u.id
GROUP BY u.id;

CREATE VIEW daily_usage_aggregate AS
SELECT user_id, date(hour_timestamp) AS usage_date,
       sum(total_tokens) AS total_tokens,
       sum(total_requests) AS total_requests
FROM hourly_usage
GROUP BY user_id, date(hour_timestamp);
