import asyncio
import os
import sys
import unittest
from unittest.mock import Mock, patch

import httpx

from services.auth_proxy import app, configured_app, create_app


class ProxyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.users = Mock()
        self.users.get_user_by_token.side_effect = {
            name: dict(id=i, is_active=True, zai_api_key="fixture-" + name)
            for i, name in enumerate(("alice", "bob"), 1)
        }.get
        self.bridge = Mock(return_value=httpx.Response(
            200, json={"model": "demo", "usage": {"input_tokens": 2, "output_tokens": 4}},
            headers={"Set-Cookie": "session=fixture", "X-Request-ID": "result"},
        ))
        self.proxy = create_app(self.users, upstream="http://tenant.invalid:38440",
                                transport=httpx.MockTransport(self.bridge))

    async def post(self, token="alice", path="/v1/messages", target=None, headers=None):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=target or self.proxy), base_url="http://offline"
        ) as client:
            return await client.post(path, headers=headers if headers is not None else {
                "authorization": "Bearer " + token,
            }, content=b"fixture")

    async def test_entrypoint_requires_auth(self):
        for path in ("/", "/docs", "/openapi.json", "/v1/messages"):
            self.assertEqual((await self.post(target=app, headers={}, path=path)).status_code, 401)

    async def test_invalid_authorization(self):
        for headers in ({}, {"authorization": "Basic alice"}, {"authorization": "Bearer alice bob"},
                        {"authorization": "Bearer unknown"},
                        [("Authorization", "Bearer alice"), ("Authorization", "Bearer bob")]):
            self.assertEqual((await self.post(headers=headers)).status_code, 401)
        self.bridge.assert_not_called()

    async def test_invalid_tenant(self):
        self.users.get_user_by_token.side_effect = None
        for active, key, status in [(False, "fixture", 401), (True, None, 503),
                                    (True, "ref:alice", 503), (True, "alice", 503)]:
            self.users.get_user_by_token.return_value = dict(id=1, is_active=active, zai_api_key=key)
            self.assertEqual((await self.post()).status_code, status)
        self.bridge.assert_not_called()

    async def test_unavailable_dependencies(self):
        for origin in ("", "http://moonbridge:38440", "http://moonbridge-zai-proxy:38440"):
            proxy = create_app(self.users, upstream=origin, transport=httpx.MockTransport(self.bridge))
            self.assertEqual((await self.post(target=proxy)).status_code, 503)
        self.assertEqual((await self.post(target=create_app())).status_code, 503)
        self.users.get_user_by_token.side_effect = RuntimeError("private")
        self.assertEqual((await self.post()).status_code, 503)
        self.bridge.assert_not_called()

    async def test_concurrent_tenant_separation(self):
        results = await asyncio.gather(*(self.post(name, "/" + name) for name in ("alice", "bob")))
        self.assertEqual([r.status_code for r in results], [200, 200])
        self.assertEqual(self.bridge.call_count, 2)
        for call in self.bridge.call_args_list:
            request = call.args[0]
            self.assertEqual(request.headers["authorization"], "Bearer fixture-" + request.url.path[1:])
        self.users.log_usage.assert_any_call(1, "demo", 6, "/alice")
        self.users.log_usage.assert_any_call(2, "demo", 6, "/bob")

    async def test_forwarding(self):
        response = await self.post(path="/v1/a%2Fb?a=1&a=2", headers={
            "Authorization": "bearer alice", "X-Api-Key": "ignored", "Cookie": "x=y",
            "Connection": "X-Remove", "X-Remove": "ignored", "Anthropic-Version": "example",
        })
        request = self.bridge.call_args.args[0]
        self.assertEqual(request.url.raw_path, b"/v1/a%2Fb?a=1&a=2")
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.content, b"fixture")
        self.assertEqual(request.headers["host"], "tenant.invalid:38440")
        self.assertEqual(request.headers["anthropic-version"], "example")
        for key in ("cookie", "x-api-key", "x-remove"):
            self.assertNotIn(key, request.headers)
        self.assertNotIn("set-cookie", response.headers)
        self.assertEqual(response.headers["x-request-id"], "result")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json()["model"], "demo")

    async def test_quota_no_fallback(self):
        self.bridge.return_value = httpx.Response(429, text="private", headers={"Retry-After": "9"})
        response = await self.post()
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "9")
        self.assertNotIn("private", response.text)
        self.bridge.assert_called_once()
        self.users.log_usage.assert_not_called()

    async def test_errors(self):
        for status, expected in ((307, 502), (400, 400), (500, 502)):
            self.bridge.return_value = httpx.Response(status, text="private",
                                                     headers={"location": "https://other.invalid"})
            response = await self.post()
            self.assertEqual(response.status_code, expected)
            self.assertNotIn("private", response.text)
        for error, expected in ((httpx.ReadTimeout, 504), (httpx.ConnectError, 502)):
            self.bridge.side_effect = error("private")
            self.assertEqual((await self.post()).status_code, expected)
        self.assertEqual(self.bridge.call_count, 5)
        self.users.log_usage.assert_not_called()

    async def test_logging_failure(self):
        self.bridge.return_value = httpx.Response(200, json={"model": "demo", "usage": {"total_tokens": 3}})
        self.users.log_usage.side_effect = RuntimeError("private")
        response = await self.post()
        self.users.log_usage.assert_called_once_with(1, "demo", 3, "/v1/messages")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private", response.text)

    async def test_configured_entrypoint(self):
        module = Mock()
        module.UserService.return_value = self.users
        settings = {"DATABASE_PATH": "/fixture/users.db",
                    "MOONBRIDGE_UPSTREAM": "http://tenant.invalid:38440"}
        with patch.dict(sys.modules, {"services.user_service": module}), patch.dict(os.environ, settings):
            target = configured_app()
        module.UserService.assert_called_once_with("/fixture/users.db")
        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", side_effect=self.bridge):
            response = await self.post(target=target)
        self.assertEqual(response.status_code, 200)
        self.users.get_user_by_token.assert_called_once_with("alice")
        self.users.log_usage.assert_called_once_with(1, "demo", 6, "/v1/messages")
