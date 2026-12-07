from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from unittest.mock import MagicMock, patch

from aiohttp import web

import hummingbot.connector.derivative.dydx_v4_perpetual.dydx_v4_perpetual_constants as CONSTANTS
from hummingbot.connector.derivative.dydx_v4_perpetual.dydx_v4_perpetual_api_order_book_data_source import (
    DydxV4PerpetualAPIOrderBookDataSource,
)
from hummingbot.connector.derivative.dydx_v4_perpetual.dydx_v4_perpetual_user_stream_data_source import (
    DydxV4PerpetualUserStreamDataSource,
)
from hummingbot.core.web_assistant.connections.connections_factory import ConnectionsFactory
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory


class DydxV4PerpetualWSCompressionTests(IsolatedAsyncioWrapperTestCase):

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await ConnectionsFactory().close()
        self._api_factory = WebAssistantsFactory(throttler=MagicMock())

    async def asyncTearDown(self) -> None:
        await ConnectionsFactory().close()
        await super().asyncTearDown()

    async def _offered_extension(self, connect) -> str:
        offered_extensions = []

        async def handler(request: web.Request) -> web.WebSocketResponse:
            offered_extensions.append(request.headers.get("Sec-WebSocket-Extensions", ""))
            websocket = web.WebSocketResponse()
            await websocket.prepare(request)
            async for _ in websocket:
                pass
            return websocket

        app = web.Application()
        app.router.add_get("/ws", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        try:
            ws_url = f"ws://127.0.0.1:{runner.addresses[0][1]}/ws"
            with patch.object(CONSTANTS, "DYDX_V4_WS_URL", ws_url):
                assistant = await connect()
            await assistant.disconnect()
        finally:
            await runner.cleanup()

        self.assertEqual(1, len(offered_extensions))
        return offered_extensions[0]

    async def test_order_book_source_offers_permessage_deflate(self):
        data_source = DydxV4PerpetualAPIOrderBookDataSource(
            trading_pairs=[], connector=MagicMock(), api_factory=self._api_factory
        )

        offered = await self._offered_extension(data_source._connected_websocket_assistant)

        self.assertIn("permessage-deflate", offered)

    async def test_user_stream_source_offers_permessage_deflate(self):
        connector = MagicMock()
        connector._dydx_v4_perpetual_chain_address = "dydx14zzueazeh0hj67cghhf9jypslcf9sh2n5k6art"
        connector.subaccount_id = "0"
        data_source = DydxV4PerpetualUserStreamDataSource(api_factory=self._api_factory, connector=connector)

        offered = await self._offered_extension(data_source._connected_websocket_assistant)

        self.assertIn("permessage-deflate", offered)
