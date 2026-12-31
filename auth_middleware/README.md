# Authentication proxy (offline draft)

Run `python -m unittest discover -s tests -p test_auth_proxy.py` from the repository
root with the packages in `auth_middleware/requirements.txt`. The tests use an
in-process ASGI client and synthetic bridge responses.

The optional Compose profile `multi-user` maps localhost port 9000 to port 8000.
It does not protect the existing direct bridge port. Keep deployment on hold.

* Issue #4 must provide a synchronous `services.user_service.UserService(DATABASE_PATH)`
  matching the protocol in `services/auth_proxy.py`. Lookup must return an active
  mapping with integer `id`, `is_active`, and the resolved tenant `zai_api_key`.
  Unresolved SQLite references are rejected. The container runs as UID 65532
  and needs access to the database directory for usage writes.
* Leave `MOONBRIDGE_UPSTREAM` unset until a trusted, isolated origin honors
  per-request bearer keys. The bundled CaptureAnthropic configuration replaces
  client authorization with its shared key in
  [overrideAuth](https://github.com/ZhiYi-R/moon-bridge/blob/c9ae8a8ee824c02ce1166893543838f3e414fde0/internal/service/proxy/anthropic.go#L114-L122).
  Never point this setting at an alias for that service.
* This draft buffers responses and records reported JSON usage only. Streaming
  accounting and reconciliation after a failed usage write remain open. A 503
  from usage logging can occur after inference, so avoid automatic retries.
