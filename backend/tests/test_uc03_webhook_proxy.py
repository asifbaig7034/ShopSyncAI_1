"""The temporary HTTPS tunnel exposes only two explicitly signed webhook paths."""

import unittest

import httpx

from backend.scripts.whatsapp_webhook_proxy import MAX_BODY_BYTES, create_app


class WebhookOnlyProxyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.forwarded = []

        def upstream(request):
            self.forwarded.append(request)
            if request.method == "GET":
                return httpx.Response(200, text="654321")
            return httpx.Response(200, json={"accepted": True})

        app = create_app(transport=httpx.MockTransport(upstream))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                        base_url="http://public.example")

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_non_webhook_routes_cannot_reach_owner_api(self):
        for path in ("/api/health", "/api/account/login", "/docs",
                     "/api/integrations/safepay/status",
                     "/api/webhooks/whatsapp/", "/api/webhooks/%77hatsapp",
                     "/api/webhooks/safepay/", "/api/integrations/safepay/return/",
                     "/api/integrations/safepay/%72eturn"):
            response = await self.client.get(path)
            self.assertEqual(response.status_code, 404, path)
        self.assertEqual((await self.client.get("/api/webhooks/%73afepay")).status_code, 405)
        self.assertEqual((await self.client.post("/api/account/login")).status_code, 404)
        self.assertEqual((await self.client.post("/api/orders/drafts",
                                                  headers={"X-SFPY-SIGNATURE": "fake"})).status_code, 404)
        self.assertEqual((await self.client.put("/api/webhooks/whatsapp")).status_code, 405)
        self.assertEqual((await self.client.get("/api/webhooks/safepay")).status_code, 405)
        self.assertEqual((await self.client.put("/api/webhooks/safepay")).status_code, 405)
        self.assertEqual((await self.client.post("/api/integrations/safepay/return")).status_code, 405)
        self.assertEqual((await self.client.post("/api/integrations/safepay/cancel")).status_code, 405)
        self.assertEqual(self.forwarded, [])

    async def test_safepay_browser_redirects_are_read_only_and_drop_query_and_auth(self):
        for page in ("return", "cancel"):
            response = await self.client.get(
                f"/api/integrations/safepay/{page}?tracker=untrusted&order_id=spoofed",
                headers={"Host": "evil.example", "Authorization": "Bearer owner-token",
                         "Cookie": "owner=session", "X-Forwarded-Host": "evil.example"},
            )
            self.assertEqual((response.status_code, response.text), (200, "654321"))
            forwarded = self.forwarded[-1]
            self.assertEqual(forwarded.method, "GET")
            self.assertEqual(str(forwarded.url),
                             f"http://127.0.0.1:8000/api/integrations/safepay/{page}")
            for header in ("authorization", "cookie", "x-forwarded-host"):
                self.assertNotIn(header, forwarded.headers)

    async def test_verification_query_is_forwarded_to_fixed_loopback_path(self):
        query = "hub.mode=subscribe&hub.challenge=654321&hub.verify_token=secret%2Fvalue"
        response = await self.client.get("/api/webhooks/whatsapp?" + query,
                                         headers={"Host": "evil.example", "Authorization": "secret"})
        self.assertEqual((response.status_code, response.text), (200, "654321"))
        self.assertEqual(str(self.forwarded[0].url),
                         "http://127.0.0.1:8000/api/webhooks/whatsapp?" + query)
        self.assertNotIn("authorization", self.forwarded[0].headers)
        self.assertNotIn("evil.example", str(self.forwarded[0].url))

    async def test_signed_post_preserves_exact_body_but_strips_owner_headers(self):
        body = '{"text":"سلام"}'.encode("utf-8")
        response = await self.client.post("/api/webhooks/whatsapp", content=body,
                                          headers={"X-Hub-Signature-256": "sha256=abc",
                                                   "Authorization": "Bearer owner-token",
                                                   "Cookie": "owner=session",
                                                   "X-Forwarded-Host": "evil.example"})
        self.assertEqual(response.json(), {"accepted": True})
        forwarded = self.forwarded[0]
        self.assertEqual(forwarded.content, body)
        self.assertEqual(forwarded.headers["x-hub-signature-256"], "sha256=abc")
        for key in ("authorization", "cookie", "x-forwarded-host"):
            self.assertNotIn(key, forwarded.headers)

    async def test_unsigned_or_oversize_requests_are_blocked_before_upstream(self):
        no_signature = await self.client.post("/api/webhooks/whatsapp", content=b"{}")
        self.assertEqual(no_signature.status_code, 403)
        too_large = await self.client.post("/api/webhooks/whatsapp",
                                            content=b"x" * (MAX_BODY_BYTES + 1),
                                            headers={"X-Hub-Signature-256": "sha256=abc"})
        self.assertEqual(too_large.status_code, 413)
        self.assertEqual(self.forwarded, [])

    async def test_safepay_post_preserves_signed_bytes_and_only_its_signature(self):
        body = b'{"event":"payment.succeeded", "amount":120000}\n'
        response = await self.client.post(
            "/api/webhooks/safepay", content=body,
            headers={"X-SFPY-SIGNATURE": "a" * 128,
                     "X-Hub-Signature-256": "sha256=should-not-forward",
                     "Authorization": "Bearer owner-token",
                     "Cookie": "owner=session",
                     "Host": "evil.example",
                     "X-Forwarded-Host": "evil.example"},
        )
        self.assertEqual(response.json(), {"accepted": True})
        forwarded = self.forwarded[0]
        self.assertEqual(forwarded.method, "POST")
        self.assertEqual(str(forwarded.url), "http://127.0.0.1:8000/api/webhooks/safepay")
        self.assertEqual(forwarded.content, body)
        self.assertEqual(forwarded.headers["x-sfpy-signature"], "a" * 128)
        for key in ("x-hub-signature-256", "authorization", "cookie", "x-forwarded-host"):
            self.assertNotIn(key, forwarded.headers)

    async def test_safepay_rejects_unsigned_ambiguous_or_alias_requests(self):
        bad_requests = (
            await self.client.post("/api/webhooks/safepay", content=b"{}"),
            await self.client.post("/api/webhooks/safepay?next=/api/orders", content=b"{}",
                                   headers={"X-SFPY-SIGNATURE": "sig"}),
            await self.client.post("/api/webhooks/%73afepay", content=b"{}",
                                   headers={"X-SFPY-SIGNATURE": "sig"}),
            await self.client.post("/api/webhooks/safepay/", content=b"{}",
                                   headers={"X-SFPY-SIGNATURE": "sig"}),
            await self.client.post("/api/webhooks/safepay", content=b"{}",
                                   headers=[("X-SFPY-SIGNATURE", "sig"),
                                            ("X-SFPY-SIGNATURE", "other")]),
            await self.client.post("/api/webhooks/safepay", content=b"x" * (MAX_BODY_BYTES + 1),
                                   headers={"X-SFPY-SIGNATURE": "sig"}),
        )
        self.assertEqual([response.status_code for response in bad_requests],
                         [403, 400, 404, 404, 403, 413])
        self.assertEqual(self.forwarded, [])


if __name__ == "__main__":
    unittest.main()
