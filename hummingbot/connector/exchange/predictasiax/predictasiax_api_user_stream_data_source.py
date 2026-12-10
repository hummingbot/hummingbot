import asyncio
from typing import TYPE_CHECKING, Optional

from hummingbot.connector.exchange.predictasiax import (
    predictasiax_constants as CONSTANTS,
    predictasiax_web_utils as web_utils,
)
from hummingbot.connector.exchange.predictasiax.predictasiax_auth import PredictasiaxAuth
from hummingbot.core.data_type.user_stream_tracker_data_source import UserStreamTrackerDataSource
from hummingbot.core.web_assistant.connections.data_types import RESTMethod, WSJSONRequest
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory
from hummingbot.core.web_assistant.ws_assistant import WSAssistant
from hummingbot.logger import HummingbotLogger

if TYPE_CHECKING:
    from hummingbot.connector.exchange.predictasiax.predictasiax_exchange import PredictasiaxExchange


class PredictasiaxAPIUserStreamDataSource(UserStreamTrackerDataSource):
    """
    Account events for the API key's account. The socket signs in with a single-use token minted
    over REST (POST /v1/ws/token, scope orders:read); a new token is minted for every connection.
    """
    _logger: Optional[HummingbotLogger] = None

    def __init__(
        self,
        auth: PredictasiaxAuth,
        connector: 'PredictasiaxExchange',
        api_factory: WebAssistantsFactory,
        domain: str = CONSTANTS.DEFAULT_DOMAIN,
    ):
        super().__init__()
        self._auth = auth
        self._connector = connector
        self._api_factory = api_factory
        self._domain = domain

    async def _sign_in_token(self) -> str:
        rest_assistant = await self._api_factory.get_rest_assistant()
        response = await rest_assistant.execute_request(
            url=web_utils.private_rest_url(CONSTANTS.WS_TOKEN_PATH_URL, domain=self._domain),
            method=RESTMethod.POST,
            data={},
            is_auth_required=True,
            throttler_limit_id=CONSTANTS.WS_TOKEN_PATH_URL,
        )
        token = (web_utils.response_data(response) or {}).get("token")
        if not token:
            raise IOError(f"No WebSocket sign-in token in response: {response}")
        return token

    async def _connected_websocket_assistant(self) -> WSAssistant:
        token = await self._sign_in_token()
        ws: WSAssistant = await self._api_factory.get_ws_assistant()
        await ws.connect(ws_url=web_utils.wss_url(self._domain), ping_timeout=CONSTANTS.WS_PING_INTERVAL)
        try:
            await ws.send(WSJSONRequest(payload={"method": "AUTH", "token": token}))
            await asyncio.wait_for(self._wait_for_sign_in(ws), timeout=CONSTANTS.WS_AUTH_TIMEOUT)
        except BaseException:
            # The base class only learns of the socket once it is returned: close it here.
            await ws.disconnect()
            raise
        return ws

    async def _wait_for_sign_in(self, ws: WSAssistant):
        async for response in ws.iter_messages():
            for message in web_utils.decode_ws_frame(response.data):
                message_type = message.get("type")
                if message_type == "authenticated":
                    self.logger().info("PredictAsiaX private WebSocket connection authenticated.")
                    return
                if message_type == "auth_denied":
                    raise ConnectionError(f"PredictAsiaX WebSocket sign-in refused: {message}")
        raise ConnectionError("PredictAsiaX WebSocket closed before sign-in completed.")

    async def _subscribe_channels(self, websocket_assistant: WSAssistant):
        # Account events are pushed to a signed-in socket without SUBSCRIBE; drop the default
        # price streams this socket does not need.
        await websocket_assistant.send(WSJSONRequest(
            payload={"method": "UNSUBSCRIBE", "params": CONSTANTS.WS_DEFAULT_CHANNELS}))

    async def _process_websocket_messages(self, websocket_assistant: WSAssistant, queue: asyncio.Queue):
        while True:
            try:
                await asyncio.wait_for(self._dispatch_messages(websocket_assistant, queue),
                                       timeout=CONSTANTS.WS_PING_INTERVAL)
                return
            except asyncio.TimeoutError:
                await websocket_assistant.send(WSJSONRequest(payload={"type": "ping"}))

    async def _dispatch_messages(self, websocket_assistant: WSAssistant, queue: asyncio.Queue):
        async for ws_response in websocket_assistant.iter_messages():
            for message in web_utils.decode_ws_frame(ws_response.data):
                if message.get("type") in CONSTANTS.WS_ACCOUNT_EVENTS:
                    queue.put_nowait(message)
