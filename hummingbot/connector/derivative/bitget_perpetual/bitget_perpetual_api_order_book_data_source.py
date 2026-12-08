import asyncio
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from hummingbot.connector.derivative.bitget_perpetual import (
    bitget_perpetual_constants as CONSTANTS,
    bitget_perpetual_web_utils as web_utils,
)
from hummingbot.core.data_type.common import TradeType
from hummingbot.core.data_type.funding_info import FundingInfo, FundingInfoUpdate
from hummingbot.core.data_type.order_book_message import OrderBookMessage, OrderBookMessageType
from hummingbot.core.data_type.perpetual_api_order_book_data_source import PerpetualAPIOrderBookDataSource
from hummingbot.core.utils.async_utils import safe_gather
from hummingbot.core.web_assistant.connections.data_types import RESTMethod, WSJSONRequest, WSPlainTextRequest
from hummingbot.core.web_assistant.rest_assistant import RESTAssistant
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory
from hummingbot.core.web_assistant.ws_assistant import WSAssistant

if TYPE_CHECKING:
    from hummingbot.connector.derivative.bitget_perpetual.bitget_perpetual_derivative import BitgetPerpetualDerivative


class BitgetPerpetualAPIOrderBookDataSource(PerpetualAPIOrderBookDataSource):
    """
    Data source for retrieving order book data from
    the Bitget Perpetual exchange via REST and WebSocket APIs.
    """

    _DYNAMIC_SUBSCRIBE_ID_START = 100
    _next_subscribe_id: int = _DYNAMIC_SUBSCRIBE_ID_START

    def __init__(
        self,
        trading_pairs: List[str],
        connector: 'BitgetPerpetualDerivative',
        api_factory: WebAssistantsFactory,
    ) -> None:
        super().__init__(trading_pairs)
        self._connector = connector
        self._api_factory = api_factory
        self._ping_task: Optional[asyncio.Task] = None
        self._ws_assistant: Optional[WSAssistant] = None
        # symbol -> (seq of the last books push, whether that push was the snapshot)
        self._book_sequences: Dict[str, Tuple[int, bool]] = {}

    async def get_last_traded_prices(
        self,
        trading_pairs: List[str],
        domain: Optional[str] = None
    ) -> Dict[str, float]:
        return await self._connector.get_last_traded_prices(trading_pairs=trading_pairs)

    async def _parse_pong_message(self) -> None:
        self.logger().debug("PING-PONG message for order book completed")

    async def _process_message_for_unknown_channel(
        self,
        event_message: Dict[str, Any],
        websocket_assistant: WSAssistant,
    ) -> None:
        if event_message == CONSTANTS.PUBLIC_WS_PONG_RESPONSE:
            await self._parse_pong_message()
        elif "event" in event_message:
            if event_message["event"] == "error":
                message = event_message.get("msg", "Unknown error")
                error_code = event_message.get("code", "Unknown code")
                raise IOError(f"Failed to subscribe to public channels: {message} ({error_code})")

            if event_message["event"] == "subscribe":
                channel: str = event_message["arg"]["topic"]
                self.logger().info(f"Subscribed to public channel: {channel.upper()}")
        else:
            self.logger().info(f"Message for unknown channel received: {event_message}")

    def _channel_originating_message(self, event_message: Dict[str, Any]) -> Optional[str]:
        channel: Optional[str] = None

        if "arg" in event_message and "action" in event_message:
            arg: Dict[str, Any] = event_message["arg"]
            response_channel: Optional[str] = arg.get("topic")

            if response_channel == CONSTANTS.PUBLIC_WS_BOOKS:
                action: Optional[str] = event_message.get("action")
                channels = {
                    "snapshot": self._snapshot_messages_queue_key,
                    "update": self._diff_messages_queue_key
                }
                channel = channels.get(action)
                if channel is not None:
                    self._validate_book_sequence(event_message)
            elif response_channel == CONSTANTS.PUBLIC_WS_TRADE:
                channel = self._trade_messages_queue_key
            elif response_channel == CONSTANTS.PUBLIC_WS_TICKER:
                channel = self._funding_info_messages_queue_key

        return channel

    def _validate_book_sequence(self, event_message: Dict[str, Any]) -> None:
        """Raises ConnectionError on a gap in the books chain, so the reconnect starts from a fresh snapshot."""
        symbol: str = event_message["arg"]["symbol"]
        is_snapshot = event_message["action"] == "snapshot"

        for entry in event_message.get("data") or []:
            if entry.get("seq") is None:
                continue
            seq = int(entry["seq"])
            previous = self._book_sequences.get(symbol)

            if not is_snapshot and previous is not None and entry.get("pseq") is not None:
                last_seq, follows_snapshot = previous
                pseq = int(entry["pseq"])
                # pseq repeats the previous push's seq; the first update after a snapshot only brackets it
                continuous = pseq <= last_seq <= seq if follows_snapshot else pseq == last_seq
                if not continuous:
                    raise ConnectionError(
                        f"Order book sequence broken for {symbol} (last seq {last_seq}, next pseq {pseq}); "
                        f"resubscribing for a fresh snapshot"
                    )

            self._book_sequences[symbol] = (seq, is_snapshot)

    async def get_funding_info(self, trading_pair: str) -> FundingInfo:
        funding_info_response = await self._request_complete_funding_info(trading_pair)
        # V3 names the next settlement "nextFundingTime" (the ticker channel uses the same name);
        # the legacy payload called it "nextUpdate". Accept either so the initial funding info is
        # always loaded - a KeyError here leaves the connector permanently un-ready for the pair.
        next_funding_time = funding_info_response.get(
            "nextFundingTime", funding_info_response.get("nextUpdate")
        )
        # The funding interval is per contract and can be 1h, 2h, 4h or 8h, so it must come from the
        # exchange instead of being assumed to be 8 hours.
        funding_interval = funding_info_response.get("fundingRateInterval")
        funding_info = FundingInfo(
            trading_pair=trading_pair,
            index_price=Decimal(funding_info_response["indexPrice"]),
            mark_price=Decimal(funding_info_response["markPrice"]),
            next_funding_utc_timestamp=int(int(next_funding_time) * 1e-3),
            rate=Decimal(funding_info_response["fundingRate"]),
            funding_interval_hours=int(Decimal(str(funding_interval))) if funding_interval is not None else None,
        )

        return funding_info

    async def _parse_any_order_book_message(
        self,
        data: Dict[str, Any],
        symbol: str,
        message_type: OrderBookMessageType,
    ) -> OrderBookMessage:
        """
        Parse a WebSocket message into an OrderBookMessage for snapshots or diffs.

        :param raw_message: The raw WebSocket message.
        :param message_type: The type of order book message (SNAPSHOT or DIFF).

        :return: The parsed order book message.
        """
        trading_pair: str = await self._connector.trading_pair_associated_to_exchange_symbol(symbol)
        update_id: int = int(data["ts"])
        timestamp: float = update_id * 1e-3

        # V3 UTA orderbook renames the depth arrays: bids -> "b", asks -> "a". Tolerate both.
        order_book_message_content: Dict[str, Any] = {
            "trading_pair": trading_pair,
            "update_id": update_id,
            "bids": data["bids"] if "bids" in data else data["b"],
            "asks": data["asks"] if "asks" in data else data["a"],
        }

        return OrderBookMessage(
            message_type=message_type,
            content=order_book_message_content,
            timestamp=timestamp
        )

    async def _parse_order_book_diff_message(
        self,
        raw_message: Dict[str, Any],
        message_queue: asyncio.Queue
    ) -> None:
        diffs_data: Dict[str, Any] = raw_message["data"]
        symbol: str = raw_message["arg"]["symbol"]

        for diff in diffs_data:
            diff_message: OrderBookMessage = await self._parse_any_order_book_message(
                data=diff,
                symbol=symbol,
                message_type=OrderBookMessageType.DIFF
            )

            message_queue.put_nowait(diff_message)

    async def _parse_order_book_snapshot_message(
        self,
        raw_message: Dict[str, Any],
        message_queue: asyncio.Queue
    ) -> None:
        snapshot_data: Dict[str, Any] = raw_message["data"]
        symbol: str = raw_message["arg"]["symbol"]

        for snapshot in snapshot_data:
            snapshot_message: OrderBookMessage = await self._parse_any_order_book_message(
                data=snapshot,
                symbol=symbol,
                message_type=OrderBookMessageType.SNAPSHOT
            )

            message_queue.put_nowait(snapshot_message)

    async def _parse_trade_message(
        self,
        raw_message: Dict[str, Any],
        message_queue: asyncio.Queue
    ) -> None:
        data: List[Dict[str, Any]] = raw_message["data"]
        symbol: str = raw_message["arg"]["symbol"]
        trading_pair: str = await self._connector.trading_pair_associated_to_exchange_symbol(symbol)

        for trade_data in data:
            # V3 UTA publicTrade channel uses abbreviated keys: i=tradeId, p=price, v=size,
            # S=side, T=timestamp.
            trade_type: float = (
                float(TradeType.BUY.value)
                if trade_data["S"] == "buy"
                else float(TradeType.SELL.value)
            )
            message_content: Dict[str, Any] = {
                "trade_id": int(trade_data["i"]),
                "trading_pair": trading_pair,
                "trade_type": trade_type,
                "amount": trade_data["v"],
                "price": trade_data["p"],
            }
            trade_message = OrderBookMessage(
                message_type=OrderBookMessageType.TRADE,
                content=message_content,
                timestamp=int(trade_data["T"]) * 1e-3,
            )
            message_queue.put_nowait(trade_message)

    async def _parse_funding_info_message(
        self,
        raw_message: Dict[str, Any],
        message_queue: asyncio.Queue
    ) -> None:
        # V3 UTA ticker pushes carry the symbol on the envelope ("arg"), not inside each data entry.
        symbol: str = raw_message["arg"]["symbol"]
        trading_pair: str = await self._connector.trading_pair_associated_to_exchange_symbol(symbol)
        data: List[Dict[str, Any]] = raw_message["data"]

        for entry in data:
            funding_update = FundingInfoUpdate(
                trading_pair=trading_pair,
                index_price=Decimal(entry["indexPrice"]),
                mark_price=Decimal(entry["markPrice"]),
                next_funding_utc_timestamp=int(int(entry["nextFundingTime"]) * 1e-3),
                rate=Decimal(entry["fundingRate"])
            )
            message_queue.put_nowait(funding_update)

    async def _request_complete_funding_info(self, trading_pair: str) -> Dict[str, Any]:
        rest_assistant: RESTAssistant = await self._api_factory.get_rest_assistant()
        funding_info: Dict[str, Any] = {}

        symbol = await self._connector.exchange_symbol_associated_to_pair(trading_pair)
        product_type = await self._connector.product_type_associated_to_trading_pair(trading_pair)

        requests = [
            (CONSTANTS.PUBLIC_FUNDING_RATE_ENDPOINT, {"symbol": symbol}),
            (CONSTANTS.PUBLIC_SYMBOL_PRICE_ENDPOINT, {"symbol": symbol, "category": product_type}),
        ]
        tasks: List[asyncio.Task] = [
            rest_assistant.execute_request(
                url=web_utils.public_rest_url(path_url=endpoint),
                throttler_limit_id=endpoint,
                params=params,
                method=RESTMethod.GET,
            )
            for endpoint, params in requests
        ]

        results = await safe_gather(*tasks)

        for result in results:
            funding_info.update(result["data"][0])

        return funding_info

    async def _connected_websocket_assistant(self) -> WSAssistant:
        websocket_assistant: WSAssistant = await self._api_factory.get_ws_assistant()

        await websocket_assistant.connect(
            ws_url=web_utils.public_ws_url(),
            message_timeout=CONSTANTS.SECONDS_TO_WAIT_TO_RECEIVE_MESSAGE,
        )

        return websocket_assistant

    async def _subscribe_channels(self, ws: WSAssistant) -> None:
        try:
            subscription_topics: List[Dict[str, str]] = []

            for trading_pair in self._trading_pairs:
                symbol = await self._connector.exchange_symbol_associated_to_pair(trading_pair)
                product_type = await self._connector.product_type_associated_to_trading_pair(
                    trading_pair
                )

                for channel in [
                    CONSTANTS.PUBLIC_WS_BOOKS,
                    CONSTANTS.PUBLIC_WS_TRADE,
                    CONSTANTS.PUBLIC_WS_TICKER,
                ]:
                    subscription_topics.append({
                        "instType": product_type.lower(),
                        "topic": channel,
                        "symbol": symbol
                    })

            await ws.send(
                WSJSONRequest({
                    "op": "subscribe",
                    "args": subscription_topics,
                })
            )

            self.logger().info("Subscribed to public channels...")
            self._ping_task = asyncio.create_task(self.send_interval_ping(ws))
        except asyncio.CancelledError:
            raise
        except Exception:
            self.logger().exception("Unexpected error occurred subscribing to public channels...")
            raise

    async def _request_order_book_snapshot(self, trading_pair: str) -> Dict[str, Any]:
        symbol: str = await self._connector.exchange_symbol_associated_to_pair(trading_pair)
        product_type: str = await self._connector.product_type_associated_to_trading_pair(trading_pair)
        rest_assistant: RESTAssistant = await self._api_factory.get_rest_assistant()

        data: Dict[str, Any] = await rest_assistant.execute_request(
            url=web_utils.public_rest_url(path_url=CONSTANTS.PUBLIC_ORDERBOOK_ENDPOINT),
            params={
                "symbol": symbol,
                "category": product_type,
                "limit": "100",
            },
            method=RESTMethod.GET,
            throttler_limit_id=CONSTANTS.PUBLIC_ORDERBOOK_ENDPOINT,
        )

        return data

    async def _order_book_snapshot(self, trading_pair: str) -> OrderBookMessage:
        snapshot_response: Dict[str, Any] = await self._request_order_book_snapshot(trading_pair)
        snapshot_data: Dict[str, Any] = snapshot_response["data"]
        update_id: int = int(snapshot_data["ts"])
        timestamp: float = update_id * 1e-3

        order_book_message_content: Dict[str, Any] = {
            "trading_pair": trading_pair,
            "update_id": update_id,
            "bids": snapshot_data["bids"] if "bids" in snapshot_data else snapshot_data["b"],
            "asks": snapshot_data["asks"] if "asks" in snapshot_data else snapshot_data["a"],
        }

        return OrderBookMessage(
            OrderBookMessageType.SNAPSHOT,
            order_book_message_content,
            timestamp
        )

    async def _send_ping(self, websocket_assistant: WSAssistant) -> None:
        ping_request = WSPlainTextRequest(CONSTANTS.PUBLIC_WS_PING_REQUEST)

        await websocket_assistant.send(ping_request)

    async def send_interval_ping(self, websocket_assistant: WSAssistant) -> None:
        """
        Coroutine to send PING messages periodically.

        :param websocket_assistant: The websocket assistant to use to send the PING message.
        """
        try:
            while True:
                await self._send_ping(websocket_assistant)
                await asyncio.sleep(CONSTANTS.WS_HEARTBEAT_TIME_INTERVAL)
        except asyncio.CancelledError:
            self.logger().info("Interval PING task cancelled")
            raise
        except Exception:
            self.logger().exception("Error sending interval PING")

    async def _on_order_stream_interruption(self, websocket_assistant: Optional[WSAssistant] = None):
        if self._ping_task is not None:
            self._ping_task.cancel()
            try:
                await self._ping_task
            except asyncio.CancelledError:
                pass
            self._ping_task = None
        # The next connection starts every pair over from a snapshot.
        self._book_sequences.clear()
        await super()._on_order_stream_interruption(websocket_assistant=websocket_assistant)

    @classmethod
    def _get_next_subscribe_id(cls) -> int:
        """Get the next subscription ID and increment the counter."""
        subscribe_id = cls._next_subscribe_id
        cls._next_subscribe_id += 1
        return subscribe_id

    async def subscribe_to_trading_pair(self, trading_pair: str) -> bool:
        """
        Subscribe to order book channels for a single trading pair dynamically.

        :param trading_pair: The trading pair to subscribe to.
        :return: True if subscription was successful, False otherwise.
        """
        if self._ws_assistant is None:
            self.logger().warning(
                f"Cannot subscribe to {trading_pair}: WebSocket connection not established."
            )
            return False

        try:
            symbol = await self._connector.exchange_symbol_associated_to_pair(trading_pair)
            product_type = await self._connector.product_type_associated_to_trading_pair(trading_pair)

            subscription_topics: List[Dict[str, str]] = []
            for channel in [
                CONSTANTS.PUBLIC_WS_BOOKS,
                CONSTANTS.PUBLIC_WS_TRADE,
                CONSTANTS.PUBLIC_WS_TICKER,
            ]:
                subscription_topics.append({
                    "instType": product_type.lower(),
                    "topic": channel,
                    "symbol": symbol
                })

            await self._ws_assistant.send(
                WSJSONRequest({
                    "op": "subscribe",
                    "args": subscription_topics,
                })
            )

            self.add_trading_pair(trading_pair)
            self.logger().info(f"Successfully subscribed to {trading_pair}")
            return True

        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.logger().error(f"Error subscribing to {trading_pair}: {e}")
            return False

    async def unsubscribe_from_trading_pair(self, trading_pair: str) -> bool:
        """
        Unsubscribe from order book channels for a single trading pair dynamically.

        :param trading_pair: The trading pair to unsubscribe from.
        :return: True if unsubscription was successful, False otherwise.
        """
        if self._ws_assistant is None:
            self.logger().warning(
                f"Cannot unsubscribe from {trading_pair}: WebSocket connection not established."
            )
            return False

        try:
            symbol = await self._connector.exchange_symbol_associated_to_pair(trading_pair)
            product_type = await self._connector.product_type_associated_to_trading_pair(trading_pair)

            unsubscription_topics: List[Dict[str, str]] = []
            for channel in [
                CONSTANTS.PUBLIC_WS_BOOKS,
                CONSTANTS.PUBLIC_WS_TRADE,
                CONSTANTS.PUBLIC_WS_TICKER,
            ]:
                unsubscription_topics.append({
                    "instType": product_type.lower(),
                    "topic": channel,
                    "symbol": symbol
                })

            await self._ws_assistant.send(
                WSJSONRequest({
                    "op": "unsubscribe",
                    "args": unsubscription_topics,
                })
            )

            self.remove_trading_pair(trading_pair)
            self.logger().info(f"Successfully unsubscribed from {trading_pair}")
            return True

        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.logger().error(f"Error unsubscribing from {trading_pair}: {e}")
            return False
