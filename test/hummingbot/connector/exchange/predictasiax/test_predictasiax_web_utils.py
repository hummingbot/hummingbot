import gzip
import json
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase

from aioresponses import aioresponses

from hummingbot.connector.exchange.predictasiax import (
    predictasiax_constants as CONSTANTS,
    predictasiax_web_utils as web_utils,
)
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory


class PredictasiaxWebUtilsTests(IsolatedAsyncioWrapperTestCase):
    def test_urls(self):
        self.assertEqual("https://api.predictasiax.com/v1/markets", web_utils.public_rest_url("/v1/markets"))
        self.assertEqual("https://api.predictasiax.com/v1/orders", web_utils.private_rest_url("/v1/orders"))
        self.assertEqual("wss://predictasiax.com/ws", web_utils.wss_url())

    def test_response_data_unwraps_envelope(self):
        self.assertEqual({"a": 1}, web_utils.response_data({"data": {"a": 1}, "meta": {}}))
        self.assertEqual({"a": 1}, web_utils.response_data({"a": 1}))
        self.assertEqual([1], web_utils.response_data([1]))

    def test_decode_ws_frame(self):
        self.assertEqual([{"type": "x"}], web_utils.decode_ws_frame({"type": "x"}))
        self.assertEqual([{"type": "x"}], web_utils.decode_ws_frame('{"type": "x"}'))
        packed = gzip.compress(json.dumps([{"type": "a"}, 3, {"type": "b"}]).encode())
        self.assertEqual([{"type": "a"}, {"type": "b"}], web_utils.decode_ws_frame(packed))
        self.assertEqual([], web_utils.decode_ws_frame(b"not gzip"))
        self.assertEqual([], web_utils.decode_ws_frame("not json"))
        self.assertEqual([], web_utils.decode_ws_frame(None))

    def test_build_api_factory(self):
        self.assertIsInstance(web_utils.build_api_factory(), WebAssistantsFactory)

    @aioresponses()
    async def test_get_current_server_time(self, mock_api):
        mock_api.get(web_utils.public_rest_url(CONSTANTS.HEALTH_PATH_URL),
                     body=json.dumps({"data": {"status": "ok"}, "meta": {"ts_ms": 1796278837912}}))
        self.assertEqual(1796278837912.0, await web_utils.get_current_server_time())
