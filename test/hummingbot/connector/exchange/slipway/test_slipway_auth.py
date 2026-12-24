import asyncio
from unittest import TestCase

from hummingbot.connector.exchange.slipway.slipway_auth import SlipwayAuth
from hummingbot.core.web_assistant.connections.data_types import RESTMethod, RESTRequest, WSJSONRequest

KEY_HEX = "1f" * 32  # noqa: mock


class SlipwayAuthTests(TestCase):

    def run_async(self, coroutine):
        return asyncio.new_event_loop().run_until_complete(coroutine)

    def test_address_from_key(self):
        auth = SlipwayAuth(private_key_hex=KEY_HEX)
        self.assertEqual("slip1767l3dc579pfeegsy0mcgrjrpu5u8m4s8unxcm", auth.address)  # noqa: mock
        self.assertEqual(bytes.fromhex(KEY_HEX), auth.private_key)

    def test_no_key(self):
        auth = SlipwayAuth(private_key_hex="")
        self.assertEqual("", auth.address)
        self.assertEqual(b"", auth.private_key)

    def test_rest_authenticate_mainnet_sends_no_code(self):
        auth = SlipwayAuth(private_key_hex=KEY_HEX)
        request = RESTRequest(method=RESTMethod.GET, url="https://api.slipway.exchange/v1/info",
                              headers={"Accept": "application/json"})
        out = self.run_async(auth.rest_authenticate(request))
        self.assertEqual({"Accept": "application/json"}, out.headers)

    def test_rest_authenticate_with_access_code(self):
        auth = SlipwayAuth(private_key_hex=KEY_HEX, access_code="practice-code")
        request = RESTRequest(method=RESTMethod.POST, url="https://example.test/v1/broadcast")
        out = self.run_async(auth.rest_authenticate(request))
        self.assertEqual("Bearer practice-code", out.headers["Authorization"])

    def test_ws_authenticate_is_passthrough(self):
        auth = SlipwayAuth(private_key_hex=KEY_HEX)
        request = WSJSONRequest(payload={})
        self.assertIs(request, self.run_async(auth.ws_authenticate(request)))
