"""Authenticated proxy for a trusted bridge that honors per-request bearer keys."""

import os
import re
from collections.abc import Mapping
from typing import Protocol

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers


class UserService(Protocol):
    def get_user_by_token(self, token: str) -> Mapping | None: ...

    def log_usage(self, user_id: int, model: str, tokens_used: int, request_type: str): ...


EXCLUDED = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "host", "content-length",
    "authorization", "x-api-key", "api-key", "apikey", "anthropic-api-key",
    "openai-api-key", "cookie", "set-cookie", "expect",
}


def filtered(headers):
    excluded = EXCLUDED.union(
        name.strip().lower()
        for value in headers.getlist("connection")
        for name in value.split(",")
    )
    return [(k, v) for k, v in headers.raw if k.decode("latin1").lower() not in excluded]


def bearer(request):
    values = request.headers.getlist("authorization")
    match = len(values) == 1 and re.fullmatch(
        r"(?i:Bearer) +([A-Za-z0-9._~+/-]+=*)", values[0]
    )
    if not match:
        raise HTTPException(401, "Invalid bearer", headers={"WWW-Authenticate": "Bearer"})
    return match[1]


def bridge_url(origin, request):
    try:
        base = httpx.URL(origin)
        if (
            base.scheme not in ("http", "https") or not base.host or base.userinfo
            or base.raw_path != b"/" or base.fragment
            or base.host.rstrip(".") in {"moonbridge", "moonbridge-zai-proxy"}
        ):
            raise ValueError
        path = request.scope["raw_path"]
        query = request.scope["query_string"]
        return base.copy_with(raw_path=path + (b"?" + query if query else b""))
    except (ValueError, httpx.InvalidURL):
        raise HTTPException(503, "Tenant bridge unavailable") from None


def usage(response):
    try:
        payload = response.json()
        counts = payload["usage"]
        total = counts.get("total_tokens")
        if total is None:
            incoming, outgoing = counts["input_tokens"], counts["output_tokens"]
            if any(type(n) is not int or n < 0 for n in (incoming, outgoing)):
                return None
            total = incoming + outgoing
        model = payload["model"]
        if isinstance(model, str) and model and type(total) is int and total >= 0:
            return model, total
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def create_app(users: UserService | None = None, *, upstream=None, transport=None):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    origin = upstream if upstream is not None else os.getenv("MOONBRIDGE_UPSTREAM", "")

    @app.api_route("/{path:path}", methods=["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"])
    async def proxy(request: Request):
        token = bearer(request)
        if users is None:
            raise HTTPException(503, "User service unavailable")
        try:
            user = await run_in_threadpool(users.get_user_by_token, token)
        except Exception:
            raise HTTPException(503, "User service unavailable") from None
        if not isinstance(user, Mapping) or user.get("is_active") not in (True, 1):
            raise HTTPException(401, "Invalid bearer", headers={"WWW-Authenticate": "Bearer"})
        uid, key = user.get("id"), user.get("zai_api_key")
        if (
            type(uid) is not int or uid <= 0 or not isinstance(key, str)
            or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", key) or key == token
        ):
            raise HTTPException(503, "Tenant credentials unavailable")
        url = bridge_url(origin, request)
        headers = filtered(request.headers)
        headers.append((b"authorization", b"Bearer " + key.encode("ascii")))
        try:
            # One cookie jar per request. Never follow redirects with tenant credentials.
            async with httpx.AsyncClient(transport=transport, trust_env=False, timeout=60) as client:
                result = await client.request(request.method, url, headers=headers, content=await request.body())
        except httpx.TimeoutException:
            raise HTTPException(504, "Bridge timeout") from None
        except httpx.HTTPError:
            raise HTTPException(502, "Bridge unavailable") from None

        if result.status_code == 429:
            retry = result.headers.get("retry-after", "")
            headers = {"Retry-After": retry} if retry.isdecimal() else {}
            raise HTTPException(429, "Tenant quota exhausted", headers=headers)
        if not result.is_success:
            status = result.status_code if result.is_client_error else 502
            raise HTTPException(status, "Bridge request failed")

        record = usage(result)
        if record:
            try:
                await run_in_threadpool(users.log_usage, uid, *record, request.url.path)
            except Exception:
                raise HTTPException(503, "Usage logging unavailable") from None
        response = Response(result.content, status_code=result.status_code)
        # HTTPX has decoded the body. Starlette computes the new length.
        response.raw_headers.extend(
            (k.lower(), v) for k, v in filtered(Headers(raw=result.headers.raw))
            if k.lower() not in (b"content-encoding", b"cache-control")
        )
        response.headers["cache-control"] = "no-store"
        return response

    return app


def configured_app():
    try:
        from services.user_service import UserService as DatabaseUsers

        users = DatabaseUsers(os.getenv("DATABASE_PATH", "/app/data/users.db"))
    except Exception:
        users = None
    return create_app(users)


app = configured_app()
