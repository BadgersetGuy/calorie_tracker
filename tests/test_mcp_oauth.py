import hashlib
import json
import os
import re
import unittest
from base64 import urlsafe_b64encode
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import test_mobile as support


ORIGIN = "https://meals.example"
REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"
BASE = ORIGIN + "/mcp/oauth"
KEY = "a-household-key-of-more-than-thirty-two-characters"


class MCPOAuthTests(unittest.TestCase):
    def setUp(self):
        support.MobileTests.setUp(self)
        self.addCleanup(support.MobileTests.tearDown, self)
        config = patch.dict(os.environ, {"MOBILE_API_TOKEN": KEY, "PUBLIC_API_URL": ORIGIN})
        config.start()
        self.addCleanup(config.stop)

    def register_client(self):
        response = self.client.post(BASE + "/register", json={"redirect_uris": [REDIRECT]})
        self.assertEqual(response.status_code, 201, response.json)
        return response.json["client_id"]

    def consent(self, client, verifier):
        code_challenge = urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        response = self.client.get(BASE + "/authorize", query_string=dict(client_id=client, redirect_uri=REDIRECT,
            response_type="code", code_challenge=code_challenge, code_challenge_method="S256", state="chatgpt",
            scope="diary", resource=ORIGIN + "/mcp"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("form-action 'self' " + REDIRECT + ";", response.headers["Content-Security-Policy"])
        self.assertIn("HttpOnly", response.headers["Set-Cookie"])
        self.assertIn("Secure", response.headers["Set-Cookie"])
        return re.search(r'name="proof" value="([^"]+)"', response.text).group(1)

    def test_browser_connection_and_refresh(self):
        metadata = self.client.post(ORIGIN + "/mcp", json={})
        self.assertEqual(metadata.status_code, 401)
        self.assertIn("/.well-known/oauth-protected-resource/mcp", metadata.headers["WWW-Authenticate"])
        resource = self.client.get(ORIGIN + "/.well-known/oauth-protected-resource/mcp").json
        self.assertEqual(resource["resource"], ORIGIN + "/mcp")
        server = self.client.get(resource["authorization_servers"][0] + "/.well-known/oauth-authorization-server").json
        self.assertEqual(server["registration_endpoint"], BASE + "/register")

        client_id = self.register_client()
        verifier = "v" * 43
        proof = self.consent(client_id, verifier)
        form = dict(proof=proof, decision="allow", household_token=KEY)
        rejected = self.client.post(BASE + "/authorize", data=dict(form, household_token="wrong-key"))
        self.assertEqual(rejected.status_code, 401)
        self.assertIn("form-action 'self' " + REDIRECT + ";", rejected.headers["Content-Security-Policy"])
        approved = self.client.post(BASE + "/authorize", data=form)
        self.assertEqual(approved.status_code, 303)
        callback = urlsplit(approved.location)
        self.assertEqual(callback.hostname, "chatgpt.com")
        parts = parse_qs(callback.query)
        self.assertEqual(parts["state"], ["chatgpt"])
        token_request = dict(grant_type="authorization_code", client_id=client_id, redirect_uri=REDIRECT,
            code=parts["code"][0], code_verifier=verifier, resource=ORIGIN + "/mcp")
        self.assertEqual(self.client.post(BASE + "/token", data=dict(token_request, code_verifier="w" * 43)).status_code, 400)
        grant = self.client.post(BASE + "/token", data=token_request)
        self.assertEqual(grant.status_code, 200, grant.json)
        self.assertEqual(grant.headers["Cache-Control"], "no-store")
        self.assertEqual(self.client.post(BASE + "/token", data=token_request).status_code, 400)

        def call_mcp(token, method, params):
            return self.client.post(ORIGIN + "/mcp", headers={"Authorization": "Bearer " + token},
                json=dict(jsonrpc="2.0", id=1, method=method, params=params))

        token = grant.json["access_token"]
        init = call_mcp(token, "initialize", {"protocolVersion": "2025-11-25"})
        self.assertEqual(init.json["result"]["protocolVersion"], "2025-11-25")
        result = call_mcp(token, "tools/call", {"name": "mobile_profiles"})
        profiles = json.loads(result.json["result"]["content"][0]["text"])["data"]
        self.assertEqual({profile["username"] for profile in profiles}, {"Me", "Wife"})
        headers = {"Authorization": "Bearer " + token}
        self.assertEqual(self.client.get("/api/v2/profiles", headers=headers).status_code, 401)
        self.assertEqual(self.client.get("/api/v2/profiles", headers={"Authorization": "Bearer " + KEY}).status_code, 200)

        refresh_request = dict(grant_type="refresh_token", client_id=client_id, refresh_token=grant.json["refresh_token"])
        refreshed = self.client.post(BASE + "/token", data=refresh_request)
        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(self.client.post(BASE + "/token", data=refresh_request).status_code, 400)
        with patch.dict(os.environ, {"MOBILE_API_TOKEN": KEY + "-rotated"}):
            self.assertEqual(call_mcp(refreshed.json["access_token"], "ping", {}).status_code, 401)

    def test_redirect_validation_and_browser_binding(self):
        for callback in ("https://attacker.example", REDIRECT + "?next=evil", REDIRECT + "/more"):
            response = self.client.post(BASE + "/register", json={"redirect_uris": [callback]})
            self.assertEqual(response.json["error"], "invalid_redirect_uri")
        proof = self.consent(self.register_client(), "v" * 43)
        form = dict(proof=proof, decision="allow", household_token=KEY)
        self.assertEqual(self.client.post(BASE.replace(ORIGIN, "https://other.example") + "/authorize", data=form).status_code, 400)
        denied = self.client.post(BASE + "/authorize", data=dict(form, decision="deny"))
        self.assertEqual(parse_qs(urlsplit(denied.location).query)["error"], ["access_denied"])
        self.assertEqual(self.client.post(BASE + "/authorize", data=form).status_code, 400)
