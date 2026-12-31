# SQLite user service

This library does not enable authentication on the proxy. Use the #3 migrations
to initialize the database before calling it. The existing Compose directory mount
maps host `data/users.db` to the default `/app/data/users.db`. With #3 available,
run `python3 scripts/run_migration.py --db data/users.db` and pass
`UserService("data/users.db")` when running on the host. The migration runner's
default filename differs.

Only trusted management code should call create, list and deactivate.
Supply a unique high-entropy random bearer value to `create_user` and a key
reference issued by a trusted key store. A prefix cannot establish provenance.
The service stores a SHA-256 reference for lookup. It accepts no passwords and
does not resolve provider credentials. Keep both bearer values and headers
out of logs. Pass the full Authorization header to lookup and usage logging.
A failed lookup returns None. A rejected usage write returns False. Database
errors propagate and callers must deny access on failure.

Run `python3 -m unittest discover -s tests -v` offline. Tests use temporary
databases with the migration runner when available, otherwise a minimal fixture.
