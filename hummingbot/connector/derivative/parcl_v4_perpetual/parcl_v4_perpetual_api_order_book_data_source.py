from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from hummingbot.connector.derivative.parcl_v4_perpetual import (
    parcl_v4_perpetual_constants as CONSTANTS,
    parcl_v4_perpetual_web_utils as web_utils,
)
from hummingbot.connector.derivative.parcl_v4_perpetual.parcl_v4_perpetual_utils import (
    unscale_funding_rate,
    unscale_price,
    unscale_size,
)
from hummingbot.core.data_type.common import TradeType
from hummingbot.core.data_type.funding_info import FundingInfo, FundingInfoUpdate
from hummingbot.core.data_type.order_book_message import OrderBookMessage, OrderBookMessageType
from hummingbot.core.data_type.perpetual_api_order_book_data_source import (
    PerpetualAPIOrderBookDataSource,
)
from hummingbot.core.web_assistant.connections.data_types import RESTMethod, WSJSONRequest
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory
from hummingbot.core.web_assistant.ws_assistant import WSAssistant
from hummingbot.logger import HummingbotLogger

if TYPE_CHECKING:
    from hummingbot.connector.derivative.parcl_v4_perpetual.parcl_v4_perpetual_derivative import (
        ParclV4PerpetualDerivative,
    )


class ParclV4PerpetualAPIOrderBookDataSource(PerpetualAPIOrderBookDataSource):
    """
    Order book, public trade, funding, and oracle market-data source for Parcl V4.

    Protocol note:
        Parcl V4's `orderbook` WebSocket channel emits complete full-book
        `orderbookSnapshot` messages on every change (there are no incremental
        orderbook deltas). Each `orderbookSnapshot` is routed directly to the
        snapshot queue so Hummingbot atomically replaces its local book state.
    """

    _logger: Optional[HummingbotLogger] = None

    def __init__(
        self,
        trading_pairs: List[str],
        connector: "ParclV4PerpetualDerivative",
        api_factory: WebAssistantsFactory,
        domain: str = CONSTANTS.DEFAULT_DOMAIN,
    ) -> None:
        super().__init__(trading_pairs)
        self._connector = connector
        self._api_factory = api_factory
        self._domain = domain
        self._update_id_counter: int = 0

    def _next_update_id(self) -> int:
        now_ms = int(time.time() * 1000)
        self._update_id_counter = max(now_ms, self._update_id_counter + 1)
        return self._update_id_counter

    async def get_last_traded_prices(
        self,
        trading_pairs: List[str],
        domain: Optional[str] = None,
    ) -> Dict[str, float]:
        return await self._connector.get_last_traded_prices(trading_pairs=trading_pairs)

    async def get_funding_info(self, trading_pair: str) -> FundingInfo:
        market_id = await self._connector.exchange_symbol_associated_to_pair(trading_pair=trading_pair)
        rest_assistant = await self._api_factory.get_rest_assistant()

        funding_data = await rest_assistant.execute_request(
            url=web_utils.public_rest_url(
                CONSTANTS.FUNDING_PATH_URL.format(market_id=market_id),
                domain=self._domain,
            ),
            method=RESTMethod.GET,
            throttler_limit_id=CONSTANTS.FUNDING_PATH_URL,
        )
        market_data = await rest_assistant.execute_request(
            url=web_utils.public_rest_url(
                CONSTANTS.MARKET_PATH_URL.format(market_id=market_id),
                domain=self._domain,
            ),
            method=RESTMethod.GET,
            throttler_limit_id=CONSTANTS.MARKET_PATH_URL,
        )

        oracle_price = unscale_price(market_data.get("oraclePrice", "0"))
        mark_price = unscale_price(market_data.get("markPrice", market_data.get("oraclePrice", "0")))
        funding_rate = unscale_funding_rate(funding_data.get("fundingRate", "0"))
        last_funding_ms = int(funding_data.get("lastFundingTimestamp", 0))
        interval_secs = int(funding_data.get("fundingIntervalSecs", 3600))
        next_funding_ts = (last_funding_ms // 1000) + interval_secs if last_funding_ms > 0 else int(time.time()) + interval_secs

        return FundingInfo(
            trading_pair=trading_pair,
            index_price=oracle_price,
            mark_price=mark_price,
            next_funding_utc_timestamp=next_funding_ts,
            rate=funding_rate,
        )

    async def _request_order_book_snapshot(self, trading_pair: str) -> Dict[str, Any]:
        market_id = await self._connector.exchange_symbol_associated_to_pair(trading_pair=trading_pair)
        rest_assistant = await self._api_factory.get_rest_assistant()
        return await rest_assistant.execute_request(
            url=web_utils.public_rest_url(
                CONSTANTS.ORDERBOOK_PATH_URL.format(market_id=market_id),
                domain=self._domain,
            ),
            method=RESTMethod.GET,
            throttler_limit_id=CONSTANTS.ORDERBOOK_PATH_URL,
        )

    async def _order_book_snapshot(self, trading_pair: str) -> OrderBookMessage:
        snapshot_response = await self._request_order_book_snapshot(trading_pair)
        return self.parse_orderbook_snapshot(
            raw_snapshot=snapshot_response,
            trading_pair=trading_pair,
            timestamp=self._time(),
        )

    def parse_orderbook_snapshot(
        self,
        raw_snapshot: Dict[str, Any],
        trading_pair: str,
        timestamp: Optional[float] = None,
    ) -> OrderBookMessage:
        """
        Parse either REST `GET /v1/markets/{id}/orderbook` or WS `orderbookSnapshot`
        into a Hummingbot `OrderBookMessage(OrderBookMessageType.SNAPSHOT)`.

        Prices are scaled by 1e8; sizes are scaled by 1e6.
        """
        ts = self._time() if timestamp is None else float(timestamp)
        update_id = self._next_update_id()

        bids = [
            [float(unscale_price(level["price"])), float(unscale_size(level["size"]))]
            for level in raw_snapshot.get("bids", [])
            if int(level.get("size", 0)) > 0
        ]
        asks = [
            [float(unscale_price(level["price"])), float(unscale_size(level["size"]))]
            for level in raw_snapshot.get("asks", [])
            if int(level.get("size", 0)) > 0
        ]
        bids.sort(key=lambda row: row[0], reverse=True)
        asks.sort(key=lambda row: row[0])

        return OrderBookMessage(
            message_type=OrderBookMessageType.SNAPSHOT,
            content={
                "trading_pair": trading_pair,
                "update_id": update_id,
                "bids": bids,
                "asks": asks,
            },
            timestamp=ts,
        )

    async def _connected_websocket_assistant(self) -> WSAssistant:
        ws: WSAssistant = await self._api_factory.get_ws_assistant()
        await ws.connect(
            ws_url=web_utils.wss_url(self._domain),
            ping_timeout=CONSTANTS.PING_TIMEOUT,
            message_timeout=CONSTANTS.WS_HEARTBEAT_TIME_INTERVAL,
        )
        return ws

    @staticmethod
    def _channels_for_market(market_id: int) -> List[Dict[str, Any]]:
        return [
            {"channel": CONSTANTS.WS_CHANNEL_ORDERBOOK, "market_id": market_id},
            {"channel": CONSTANTS.WS_CHANNEL_TRADES, "market_id": market_id},
            {"channel": CONSTANTS.WS_CHANNEL_FUNDING, "market_id": market_id},
            {"channel": CONSTANTS.WS_CHANNEL_ORACLE, "market_id": market_id},
        ]

    async def _subscribe_channels(self, ws: WSAssistant) -> None:
        try:
            channels: List[Dict[str, Any]] = []
            for trading_pair in self._trading_pairs:
                market_id_str = await self._connector.exchange_symbol_associated_to_pair(
                    trading_pair=trading_pair
                )
                channels.extend(self._channels_for_market(int(market_id_str)))
            if channels:
                subscribe_request = WSJSONRequest(
                    payload={
                        "type": "subscribe",
                        "channels": channels,
                    }
                )
                await ws.send(subscribe_request)
                self.logger().info(
                    f"Subscribed to Parcl V4 public channels for {len(self._trading_pairs)} market(s)."
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            self.logger().error(
                "Unexpected error occurred subscribing to Parcl V4 order book channels.",
                exc_info=True,
            )
            raise

    async def subscribe_to_trading_pair(self, trading_pair: str) -> bool:
        """Dynamically subscribe to public channels for a single trading pair."""
        if self._ws_assistant is None:
            self.logger().warning(
                f"Cannot subscribe to {trading_pair}: WebSocket connection not established."
            )
            return False
        try:
            market_id_str = await self._connector.exchange_symbol_associated_to_pair(
                trading_pair=trading_pair
            )
            subscribe_request = WSJSONRequest(
                payload={
                    "type": "subscribe",
                    "channels": self._channels_for_market(int(market_id_str)),
                }
            )
            await self._ws_assistant.send(subscribe_request)
            self.add_trading_pair(trading_pair)
            self.logger().info(f"Subscribed to Parcl V4 public channels for {trading_pair}.")
            return True
        except asyncio.CancelledError:
            raise
        except Exception:
            self.logger().exception(f"Error subscribing to {trading_pair}.")
            return False

    async def unsubscribe_from_trading_pair(self, trading_pair: str) -> bool:
        """Dynamically unsubscribe from public channels for a single trading pair."""
        if self._ws_assistant is None:
            self.logger().warning(
                f"Cannot unsubscribe from {trading_pair}: WebSocket connection not established."
            )
            return False
        try:
            market_id_str = await self._connector.exchange_symbol_associated_to_pair(
                trading_pair=trading_pair
            )
            unsubscribe_request = WSJSONRequest(
                payload={
                    "type": "unsubscribe",
                    "channels": self._channels_for_market(int(market_id_str)),
                }
            )
            await self._ws_assistant.send(unsubscribe_request)
            self.remove_trading_pair(trading_pair)
            self.logger().info(f"Unsubscribed from Parcl V4 public channels for {trading_pair}.")
            return True
        except asyncio.CancelledError:
            raise
        except Exception:
            self.logger().exception(f"Error unsubscribing from {trading_pair}.")
            return False

    def _channel_originating_message(self, event_message: Dict[str, Any]) -> str:
        if not isinstance(event_message, dict):
            return ""
        msg_type = event_message.get("type")
        if msg_type == CONSTANTS.WS_MSG_ORDERBOOK_SNAPSHOT:
            # Parcl V4 emits full snapshots on every book change — never deltas.
            return self._snapshot_messages_queue_key
        if msg_type == CONSTANTS.WS_MSG_FILL:
            return self._trade_messages_queue_key
        if msg_type in (CONSTANTS.WS_MSG_FUNDING_UPDATE, CONSTANTS.WS_MSG_ORACLE_UPDATE):
            return self._funding_info_messages_queue_key
        return ""

    async def _parse_order_book_snapshot_message(
        self,
        raw_message: Dict[str, Any],
        message_queue: asyncio.Queue,
    ) -> None:
        market_id = raw_message.get("market_id", raw_message.get("marketId"))
        if market_id is None:
            return
        trading_pair = await self._connector.trading_pair_associated_to_exchange_symbol(
            symbol=str(market_id)
        )
        snapshot_msg = self.parse_orderbook_snapshot(
            raw_snapshot=raw_message,
            trading_pair=trading_pair,
            timestamp=self._time(),
        )
        message_queue.put_nowait(snapshot_msg)

    async def _parse_order_book_diff_message(
        self,
        raw_message: Dict[str, Any],
        message_queue: asyncio.Queue,
    ) -> None:
        # Parcl V4 has no incremental deltas; if routed here, treat as full snapshot replacement.
        await self._parse_order_book_snapshot_message(raw_message, message_queue)

    async def _parse_trade_message(
        self,
        raw_message: Dict[str, Any],
        message_queue: asyncio.Queue,
    ) -> None:
        market_id = raw_message.get("market_id")
        if market_id is None:
            return
        trading_pair = await self._connector.trading_pair_associated_to_exchange_symbol(
            symbol=str(market_id)
        )
        taker_side = str(raw_message.get("taker_side", "Long"))
        trade_type = float(TradeType.BUY.value) if taker_side == "Long" else float(TradeType.SELL.value)
        raw_ts = raw_message.get("timestamp")
        timestamp = (float(raw_ts) / 1000.0) if raw_ts is not None else self._time()
        trade_id = raw_message.get("tx_hash") or (
            f"{raw_message.get('taker_order_id', 0)}:{raw_message.get('maker_order_id', 0)}:{int(timestamp * 1000)}"
        )

        trade_message = OrderBookMessage(
            message_type=OrderBookMessageType.TRADE,
            content={
                "trading_pair": trading_pair,
                "trade_type": trade_type,
                "trade_id": str(trade_id),
                "price": float(unscale_price(raw_message["price"])),
                "amount": float(unscale_size(raw_message["size"])),
            },
            timestamp=timestamp,
        )
        message_queue.put_nowait(trade_message)

    async def _parse_funding_info_message(
        self,
        raw_message: Dict[str, Any],
        message_queue: asyncio.Queue,
    ) -> None:
        market_id = raw_message.get("market_id")
        if market_id is None:
            return
        trading_pair = await self._connector.trading_pair_associated_to_exchange_symbol(
            symbol=str(market_id)
        )
        msg_type = raw_message.get("type")

        if msg_type == CONSTANTS.WS_MSG_FUNDING_UPDATE:
            rate = unscale_funding_rate(raw_message["funding_rate"])
            last_ts_ms = int(raw_message.get("last_funding_timestamp", 0))
            market_info = self._connector.get_cached_market_info(trading_pair) or {}
            interval_secs = int(market_info.get("fundingIntervalSecs", 3600))
            next_ts = (last_ts_ms // 1000) + interval_secs if last_ts_ms > 0 else None
            update = FundingInfoUpdate(
                trading_pair=trading_pair,
                rate=rate,
                next_funding_utc_timestamp=next_ts,
            )
            message_queue.put_nowait(update)
        elif msg_type == CONSTANTS.WS_MSG_ORACLE_UPDATE:
            oracle_price = unscale_price(raw_message["price"])
            self._connector.update_cached_oracle_from_ws(trading_pair, raw_message)
            update = FundingInfoUpdate(
                trading_pair=trading_pair,
                index_price=oracle_price,
            )
            message_queue.put_nowait(update)

    async def _process_websocket_messages(self, websocket_assistant: WSAssistant) -> None:
        while True:
            try:
                await super()._process_websocket_messages(websocket_assistant=websocket_assistant)
                break
            except asyncio.TimeoutError:
                ping_request = WSJSONRequest(payload={"type": "ping"})
                await websocket_assistant.send(ping_request)
