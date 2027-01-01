import asyncio
import time
from collections import defaultdict
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional

# from bidict import bidict
from hummingbot.connector.derivative.derive_perpetual import (
    derive_perpetual_constants as CONSTANTS,
    derive_perpetual_web_utils as web_utils,
)
from hummingbot.core.data_type.common import TradeType
from hummingbot.core.data_type.funding_info import FundingInfo, FundingInfoUpdate
from hummingbot.core.data_type.order_book_message import OrderBookMessage, OrderBookMessageType
from hummingbot.core.data_type.perpetual_api_order_book_data_source import PerpetualAPIOrderBookDataSource
from hummingbot.core.web_assistant.connections.data_types import WSJSONRequest
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory
from hummingbot.core.web_assistant.ws_assistant import WSAssistant
from hummingbot.logger import HummingbotLogger

if TYPE_CHECKING:
    from hummingbot.connector.derivative.derive_perpetual.derive_perpetual_derivative import DerivePerpetualDerivative


class DerivePerpetualAPIOrderBookDataSource(PerpetualAPIOrderBookDataSource):
    _bpobds_logger: Optional[HummingbotLogger] = None
    _trading_pair_symbol_map: Dict[str, Mapping[str, str]] = {}
    _mapping_initialization_lock = asyncio.Lock()

    HEARTBEAT_TIME_INTERVAL = 30.0
    TRADE_STREAM_ID = 1
    DIFF_STREAM_ID = 2
    ONE_HOUR = 60 * 60

    _logger: Optional[HummingbotLogger] = None

    _DYNAMIC_SUBSCRIBE_ID_START = 100
    _next_subscribe_id: int = _DYNAMIC_SUBSCRIBE_ID_START

    # How long the first order book for a pair is waited for, in seconds.
    INITIAL_SNAPSHOT_TIMEOUT = 100.0

    def __init__(self,
                 trading_pairs: List[str],
                 connector: 'DerivePerpetualDerivative',
                 api_factory: WebAssistantsFactory,
                 domain: str = CONSTANTS.DEFAULT_DOMAIN):
        super().__init__(trading_pairs)
        self._connector = connector
        self._domain = domain
        self._api_factory = api_factory
        self._snapshot_messages = {}
        self._snapshot_received: Dict[str, asyncio.Event] = {}
        self._trading_pairs: List[str] = trading_pairs
        self._message_queue: Dict[str, asyncio.Queue] = defaultdict(asyncio.Queue)
        self._trade_messages_queue_key = CONSTANTS.TRADE_EVENT_TYPE
        self._funding_info_messages_queue_key = CONSTANTS.FUNDING_INFO_STREAM_ID
        self._snapshot_messages_queue_key = "order_book_snapshot"

    async def get_last_traded_prices(self,
                                     trading_pairs: List[str],
                                     domain: Optional[str] = None) -> Dict[str, float]:
        return await self._connector.get_last_traded_prices(trading_pairs=trading_pairs)

    async def get_funding_info(self, trading_pair: str) -> FundingInfo:
        general_info = await self._request_complete_funding_info(trading_pair)
        data = general_info["result"]
        # v3 slim ticker: index is "I", mark is "M" and the hourly funding rate is "f".
        # perp_details is no longer part of the ticker payload.
        funding_info = FundingInfo(
            trading_pair=trading_pair,
            index_price=Decimal(str(data["I"])),
            mark_price=Decimal(str(data["M"])),
            next_funding_utc_timestamp=self._next_funding_time(),
            rate=Decimal(str(data["f"])),
            funding_interval_hours=CONSTANTS.FUNDING_INTERVAL_SECONDS // 3600,
        )
        return funding_info

    async def listen_for_funding_info(self, output: asyncio.Queue):
        """
        Reads the funding info events from WebSocket queue and updates the local funding info information.
        """
        message_queue = self._message_queue[self._funding_info_messages_queue_key]
        while True:
            try:
                funding_info_event = await message_queue.get()
                await self._parse_funding_info_message(funding_info_event, output)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.logger().exception("Unexpected error when processing public funding info updates from exchange")
                await self._sleep(5)

    async def _request_order_book_snapshot(self, trading_pair: str) -> Dict[str, Any]:
        """
        The latest order book for a pair, in the shape of the websocket message it arrived in.

        Derive publishes whole books on the orderbook channel rather than serving one over REST.
        listen_for_order_book_snapshots is the only reader of that channel's queue and keeps the
        latest book for each pair, so the first request for a pair waits here for it to arrive.

        The queue must not be read from here as well. Each message reaches one reader only, and a
        reader that gives up its place every second is always behind one that does not: on a
        channel publishing once a second, as the testnet's spot books do, the listener took every
        message and this request failed after 100 attempts with the book already cached.
        """
        if trading_pair not in self._snapshot_messages:
            try:
                await asyncio.wait_for(
                    self._snapshot_received_event(trading_pair).wait(), timeout=self.INITIAL_SNAPSHOT_TIMEOUT
                )
            except asyncio.TimeoutError:
                raise RuntimeError(
                    f"Failed to receive orderbook snapshot for {trading_pair} within "
                    f"{self.INITIAL_SNAPSHOT_TIMEOUT:.0f} seconds. Make sure the main WebSocket connection is active."
                )

        cached_snapshot = self._snapshot_messages[trading_pair]
        # Convert OrderBookMessage back to dict format for compatibility
        return {
            "params": {
                "data": {
                    "instrument_name": await self._connector.exchange_symbol_associated_to_pair(trading_pair),
                    "publish_id": cached_snapshot.update_id,
                    "bids": cached_snapshot.bids,
                    "asks": cached_snapshot.asks,
                    "timestamp": cached_snapshot.timestamp * 1000  # Convert back to milliseconds
                }
            }
        }

    def _snapshot_received_event(self, trading_pair: str) -> asyncio.Event:
        return self._snapshot_received.setdefault(trading_pair, asyncio.Event())

    async def _request_order_book_snapshots(self, output: asyncio.Queue):
        """
        What the snapshot listener does when its channel has been silent for an hour. There is no
        REST book to fetch instead, so the last book each pair had is passed on again. A pair that
        has never had one is left alone: waiting for it here would be the listener waiting on
        itself, since it is the listener that receives the books.
        """
        for trading_pair in self._trading_pairs:
            if trading_pair in self._snapshot_messages:
                output.put_nowait(await self._order_book_snapshot(trading_pair))

    async def _subscribe_channels(self, ws: WSAssistant):
        """
        Subscribes to the trade events and diff orders events through the provided websocket connection.

        :param ws: the websocket assistant used to connect to the exchange
        """
        try:
            params = []

            for trading_pair in self._trading_pairs:
                # NB: DONT want exchange_symbol_associated_with_trading_pair, to avoid too much request
                symbol = await self._connector.exchange_symbol_associated_to_pair(trading_pair=trading_pair)
                params.append(f"trades.{symbol.upper()}")
                params.append(CONSTANTS.WS_ORDER_BOOK_CHANNEL.format(instrument_name=symbol.upper()))
                params.append(f"ticker_slim.{symbol.upper()}.1000")

            trades_payload = {
                "method": "subscribe",
                "params": {
                    "channels": params
                }
            }
            subscribe_trade_request: WSJSONRequest = WSJSONRequest(payload=trades_payload)
            await ws.send(subscribe_trade_request)

            self.logger().info("Subscribed to public order book, trade channels...")
        except asyncio.CancelledError:
            raise
        except Exception:
            self.logger().error("Unexpected error occurred subscribing to order book data streams.")
            raise

    async def _connected_websocket_assistant(self) -> WSAssistant:
        url = f"{web_utils.wss_url(self._domain)}"
        ws: WSAssistant = await self._api_factory.get_ws_assistant()
        await ws.connect(ws_url=url, ping_timeout=CONSTANTS.WS_HEARTBEAT_TIME_INTERVAL)
        return ws

    async def _order_book_snapshot(self, trading_pair: str) -> OrderBookMessage:
        snapshot_timestamp: float = self._time()
        snapshot_response: Dict[str, Any] = await self._request_order_book_snapshot(trading_pair)
        snapshot_response.update({"trading_pair": trading_pair})
        data = snapshot_response["params"]["data"]
        snapshot_msg: OrderBookMessage = OrderBookMessage(OrderBookMessageType.SNAPSHOT, {
            "trading_pair": trading_pair,
            "update_id": int(data['publish_id']),
            "bids": [[i[0], i[1]] for i in data.get('bids', [])],
            "asks": [[i[0], i[1]] for i in data.get('asks', [])],
        }, timestamp=snapshot_timestamp)
        return snapshot_msg

    async def _parse_order_book_snapshot_message(self, raw_message: Dict[str, Any], message_queue: asyncio.Queue):
        trading_pair = await self._connector.trading_pair_associated_to_exchange_symbol(
            raw_message["params"]["data"]["instrument_name"])
        data = raw_message["params"]["data"]
        timestamp: float = raw_message["params"]["data"]["timestamp"] * 1e-3
        trade_message: OrderBookMessage = OrderBookMessage(OrderBookMessageType.SNAPSHOT, {
            "trading_pair": trading_pair,
            "update_id": int(data['publish_id']),
            "bids": [[i[0], i[1]] for i in data.get('bids', [])],
            "asks": [[i[0], i[1]] for i in data.get('asks', [])],
        }, timestamp=timestamp)
        self._snapshot_messages[trading_pair] = trade_message
        self._snapshot_received_event(trading_pair).set()
        message_queue.put_nowait(trade_message)

    async def _parse_trade_message(self, raw_message: Dict[str, Any], message_queue: asyncio.Queue):
        data = raw_message["params"]["data"]
        for trade_data in data:
            trading_pair = await self._connector.trading_pair_associated_to_exchange_symbol(
                trade_data["instrument_name"])
            trade_message: OrderBookMessage = OrderBookMessage(OrderBookMessageType.TRADE, {
                "trading_pair": trading_pair,
                "trade_type": float(TradeType.SELL.value) if trade_data["direction"] == "sell" else float(
                    TradeType.BUY.value),
                "trade_id": trade_data["trade_id"],
                "price": float(trade_data["trade_price"]),
                "amount": float(trade_data["trade_amount"])
            }, timestamp=trade_data["timestamp"] * 1e-3)
            message_queue.put_nowait(trade_message)

    async def listen_for_order_book_diffs(self, raw_message: Dict[str, Any], message_queue: asyncio.Queue):
        pass

    def _channel_originating_message(self, event_message: Dict[str, Any]) -> str:
        channel = ""
        if "error" not in event_message:
            if "params" in event_message:
                stream_name = event_message["params"]["channel"]
                if "orderbook" in stream_name:
                    channel = self._snapshot_messages_queue_key
                elif "trades" in stream_name:
                    channel = self._trade_messages_queue_key
                elif "ticker_slim" in stream_name:
                    channel = self._funding_info_messages_queue_key
            return channel

    async def _parse_funding_info_message(self, raw_message: Dict[str, Any], message_queue: asyncio.Queue):

        data: Dict[str, Any] = raw_message["params"]["data"]
        # ticker_slim.ETH-PERP.1000

        symbol = raw_message["params"]["channel"].split(".")[1]
        trading_pair = await self._connector.trading_pair_associated_to_exchange_symbol(symbol)

        if trading_pair not in self._trading_pairs:
            return
        funding_info = FundingInfoUpdate(
            trading_pair=trading_pair,
            index_price=Decimal(data["instrument_ticker"]["I"]),
            mark_price=Decimal(data["instrument_ticker"]["M"]),
            next_funding_utc_timestamp=self._next_funding_time(),
            rate=Decimal(data["instrument_ticker"]["f"]),
        )

        message_queue.put_nowait(funding_info)

    async def _request_complete_funding_info(self, trading_pair: str):
        # This used to build the instrument name by string-replacing USDC with PERP, which
        # silently produces the wrong symbol for any contract not quoted in USDC.
        pair = await self._connector.exchange_symbol_associated_to_pair(trading_pair=trading_pair)
        payload = {
            "instrument_name": pair,
        }
        exchange_info = await self._connector._api_post(path_url=CONSTANTS.TICKER_PRICE_CHANGE_PATH_URL,
                                                        data=payload)
        if "error" in exchange_info:
            self.logger().warning(f"Error: {exchange_info['error']['message']}")
        return exchange_info

    def _next_funding_time(self) -> int:
        """
        Start of the next funding interval, in seconds.

        v3 documents the ticker's "f" as the current *hourly* funding rate and perp_details
        carries hourly min/max bounds, so funding still settles hourly.
        """
        interval = CONSTANTS.FUNDING_INTERVAL_SECONDS
        return int(((time.time() // interval) + 1) * interval)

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
            symbol = await self._connector.exchange_symbol_associated_to_pair(trading_pair=trading_pair)
            params = [
                f"trades.{symbol.upper()}",
                CONSTANTS.WS_ORDER_BOOK_CHANNEL.format(instrument_name=symbol.upper()),
                f"ticker_slim.{symbol.upper()}.1000",
            ]

            trades_payload = {
                "method": "subscribe",
                "params": {
                    "channels": params
                }
            }
            subscribe_request: WSJSONRequest = WSJSONRequest(payload=trades_payload)
            await self._ws_assistant.send(subscribe_request)

            self.add_trading_pair(trading_pair)

            # Wait for WebSocket subscription to be established and start receiving messages
            # This prevents the race condition where _request_order_book_snapshot tries to
            # read from the queue before any messages have arrived
            await asyncio.sleep(2.0)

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
            symbol = await self._connector.exchange_symbol_associated_to_pair(trading_pair=trading_pair)
            params = [
                f"trades.{symbol.upper()}",
                CONSTANTS.WS_ORDER_BOOK_CHANNEL.format(instrument_name=symbol.upper()),
                f"ticker_slim.{symbol.upper()}.1000",
            ]

            trades_payload = {
                "method": "unsubscribe",
                "params": {
                    "channels": params
                }
            }
            unsubscribe_request: WSJSONRequest = WSJSONRequest(payload=trades_payload)
            await self._ws_assistant.send(unsubscribe_request)

            self.remove_trading_pair(trading_pair)
            self.logger().info(f"Successfully unsubscribed from {trading_pair}")
            return True

        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.logger().error(f"Error unsubscribing from {trading_pair}: {e}")
            return False
