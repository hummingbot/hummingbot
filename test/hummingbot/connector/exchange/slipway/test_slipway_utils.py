import asyncio
from unittest import TestCase

from hummingbot.connector.exchange.slipway import (
    slipway_constants as CONSTANTS,
    slipway_utils as utils,
    slipway_web_utils as web_utils,
)
from hummingbot.core.web_assistant.connections.data_types import RESTMethod, RESTRequest


class SlipwayUtilsTests(TestCase):

    def test_config_map_defaults(self):
        cm = utils.SlipwayConfigMap(slipway_private_key="ab" * 32)
        self.assertEqual("slipway", cm.connector)
        self.assertEqual("", cm.slipway_access_code.get_secret_value())
        self.assertEqual(CONSTANTS.REST_URL, cm.slipway_api_url)
        self.assertEqual("ATOM-USDC", utils.EXAMPLE_PAIR)
        self.assertEqual(CONSTANTS.QUOTE, utils.DEFAULT_FEES.percent_fee_token)

    def test_urls(self):
        self.assertEqual("https://api.slipway.exchange/v1/book", web_utils.public_rest_url(CONSTANTS.BOOK_PATH))
        self.assertEqual("https://api.slipway.exchange/v1/book",
                         web_utils.private_rest_url(CONSTANTS.BOOK_PATH, domain="slipway"))
        self.assertEqual("https://example.test/practice/v1/info",
                         web_utils.public_rest_url(CONSTANTS.INFO_PATH, domain="https://example.test/practice/"))

    def test_pre_processor_adds_code_and_content_type(self):
        loop = asyncio.new_event_loop()
        request = RESTRequest(method=RESTMethod.GET, url="https://example.test/v1/info")
        out = loop.run_until_complete(web_utils.SlipwayRESTPreProcessor("abc").pre_process(request))
        self.assertEqual("Bearer abc", out.headers["Authorization"])
        self.assertEqual("application/json", out.headers["Content-Type"])
        out = loop.run_until_complete(web_utils.SlipwayRESTPreProcessor("").pre_process(
            RESTRequest(method=RESTMethod.GET, url="https://example.test/v1/info")))
        self.assertNotIn("Authorization", out.headers)

    def test_server_time_and_factory(self):
        loop = asyncio.new_event_loop()
        self.assertGreater(loop.run_until_complete(web_utils.get_current_server_time()), 0)
        self.assertIsNotNone(web_utils.build_api_factory())
