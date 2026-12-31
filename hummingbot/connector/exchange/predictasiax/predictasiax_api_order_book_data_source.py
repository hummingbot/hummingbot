import asyncio
import itertools
from collections import deque
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Tuple

from hummingbot.connector.exchange.predictasiax import (
    predictasiax_constants as CONSTANTS,
    predictasiax_web_utils as web_utils,
)
from hummingbot.core.data_type.common import TradeType
from hummingbot.core.data_type.order_book_message import OrderBookMessage, OrderBookMessageType
from hummingbot.core.data_type.order_book_tracker_data_source import OrderBookTrackerDataSource
from hummingbot.core.web_assistant.connections.data_types import RESTMethod, WSJSONRequest
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory
from hummingbot.core.web_assistant.ws_assistant import WSAssistant

if TYPE_CHECKING:
    from hummingbot.connector.exchange.predictasiax.predictasiax_exchange import PredictasiaxExchange

ONE = Decimal("1")


def _levels(raw_levels: Any) -> List[Tuple[Decimal, Decimal]]:
    levels = []
    for level in raw_levels or []:
        try:
            price = Decimal(str(level[0]))
            size = Decimal(str(level[1]))
        except Exception:
            continue
        if size >= 0 and 0 < price < 1:
            levels.append((price, size))
    return levels


def _rows(levels: Iterable[Tuple[Decimal, Decimal]], descending: bool) -> List[List[str]]:
    return [[str(price), str(size)] for price, size in sorted(levels, key=lambda lv: lv[0], reverse=descending)]


def outcome_levels(
    bids: Any, asks: Any, outcome: str
) -> Tuple[List[List[str]], List[List[str]]]:
    """
    Bids and asks of one outcome from the consolidated YES book.

    The YES book already includes the liquidity of the NO side: YES bids include NO asks at
    1 - p, YES asks include NO bids at 1 - p. The NO book is the exact complement: NO bids = 1 - YES asks, NO asks = 1 - YES bids. Bids come best (highest) first,
    asks best (lowest) first. Sizes are kept as sent, so a size of 0 (a removed level in a
    delta) passes through.
    """
    yes_bids, yes_asks = _levels(bids), _levels(asks)
    if outcome == "YES":
        return _rows(yes_bids, descending=True), _rows(yes_asks, descending=False)
    no_bids = [(ONE - price, size) for price, size in yes_asks]
    no_asks = [(ONE - price, size) for price, size in yes_bids]
    return _rows(no_bids, descending=True), _rows(no_asks, descending=False)


class PredictasiaxAPIOrderBookDataSource(OrderBookTrackerDataSource):
    """
    Order books from the exchange's market data channel. Each market is one consolidated YES book
    kept by sequence number: a snapshot, then deltas with absolute level sizes. A missing sequence
    number triggers a fresh snapshot. Snapshots and deltas are parsed by separate tasks, so deltas
    parsed while a market waits for its snapshot are held and replayed after it, from the snapshot's
    sequence number on. Both trading pairs of a market (YES and NO) are fed from the same book, the
    NO pair as its complement.
    """

    def __init__(
        self,
        trading_pairs: List[str],
        connector: 'PredictasiaxExchange',
        api_factory: WebAssistantsFactory,
        domain: str = CONSTANTS.DEFAULT_DOMAIN,
    ):
        super().__init__(trading_pairs)
        self._connector = connector
        self._api_factory = api_factory
        self._domain = domain
        self._ws_assistant: Optional[WSAssistant] = None
        # market id -> (epoch, seq) of the last applied book message; absent = waiting for a snapshot
        self._book_seq: Dict[str, Tuple[int, int]] = {}
        # market id -> deltas parsed while the market waited for a snapshot, in arrival order
        self._pending_deltas: Dict[str, deque] = {}
        self._diff_output_queue: Optional[asyncio.Queue] = None
        self._trade_counter = itertools.count(1)

    async def get_last_traded_prices(self, trading_pairs: List[str], domain: Optional[str] = None) -> Dict[str, float]:
        markets = await self._connector.fetch_all_markets()
        prices_by_market = {str(m.get("id")): (m.get("prices") or {}) for m in markets}
        result = {}
        for trading_pair in trading_pairs:
            market_id, outcome = await self._connector.market_and_outcome(trading_pair)
            price = prices_by_market.get(market_id, {}).get(outcome.lower())
            if price is not None:
                result[trading_pair] = float(price)
        return result

    # ----- subscriptions

    async def _markets_of(self, trading_pairs: Iterable[str]) -> List[str]:
        markets = []
        for trading_pair in trading_pairs:
            market_id, _ = await self._connector.market_and_outcome(trading_pair)
            if market_id not in markets:
                markets.append(market_id)
        return markets

    @staticmethod
    def _topic(market_id: str) -> str:
        return CONSTANTS.WS_BOOK_TOPIC.format(market_id)

    async def _send(self, method: str, topics: List[str]) -> bool:
        ws = self._ws_assistant
        if ws is None or not topics:
            return False
        await ws.send(WSJSONRequest(payload={"method": method, "params": topics}))
        return True

    async def subscribe_to_trading_pair(self, trading_pair: str) -> bool:
        if trading_pair in self._trading_pairs:
            self.logger().warning(f"{trading_pair} already subscribed. Ignoring request.")
            return True
        market_id, _ = await self._connector.market_and_outcome(trading_pair)
        already = market_id in await self._markets_of(self._trading_pairs)
        self.add_trading_pair(trading_pair)
        if already:
            # The other outcome of this market is tracked: replay the book for the new pair.
            return await self._send(CONSTANTS.WS_BOOK_RESYNC_METHOD, [self._topic(market_id)]) or True
        try:
            await self._send("SUBSCRIBE", [self._topic(market_id)])
        except asyncio.CancelledError:
            raise
        except Exception:
            self.logger().exception(f"Error subscribing to the order book of {trading_pair}.")
            return False
        return True

    async def unsubscribe_from_trading_pair(self, trading_pair: str) -> bool:
        if trading_pair not in self._trading_pairs:
            self.logger().warning(f"{trading_pair} not subscribed. Ignoring request.")
            return True
        market_id, _ = await self._connector.market_and_outcome(trading_pair)
        self.remove_trading_pair(trading_pair)
        if market_id in await self._markets_of(self._trading_pairs):
            return True
        self._book_seq.pop(market_id, None)
        self._pending_deltas.pop(market_id, None)
        try:
            await self._send("UNSUBSCRIBE", [self._topic(market_id)])
        except asyncio.CancelledError:
            raise
        except Exception:
            self.logger().exception(f"Error unsubscribing from the order book of {trading_pair}.")
            return False
        return True

    async def _connected_websocket_assistant(self) -> WSAssistant:
        ws: WSAssistant = await self._api_factory.get_ws_assistant()
        await ws.connect(ws_url=web_utils.wss_url(self._domain), ping_timeout=CONSTANTS.WS_PING_INTERVAL)
        return ws

    async def _subscribe_channels(self, ws: WSAssistant):
        try:
            self._ws_assistant = ws
            self._book_seq.clear()
            self._pending_deltas.clear()
            await ws.send(WSJSONRequest(payload={"method": "UNSUBSCRIBE", "params": CONSTANTS.WS_DEFAULT_CHANNELS}))
            topics = [self._topic(m) for m in await self._markets_of(self._trading_pairs)]
            if topics:
                await ws.send(WSJSONRequest(payload={"method": "SUBSCRIBE", "params": topics}))
            self.logger().info("Subscribed to public order book channels...")
        except asyncio.CancelledError:
            raise
        except Exception:
            self.logger().error("Unexpected error occurred subscribing to order book streams...", exc_info=True)
            raise

    async def _on_order_stream_interruption(self, websocket_assistant: Optional[WSAssistant] = None):
        self._ws_assistant = None
        self._book_seq.clear()
        self._pending_deltas.clear()
        await super()._on_order_stream_interruption(websocket_assistant)

    async def _process_websocket_messages(self, websocket_assistant: WSAssistant):
        # The proxy closes a socket after 60 seconds without traffic: send an application ping
        # whenever the stream has been quiet for WS_PING_INTERVAL seconds.
        while True:
            try:
                await asyncio.wait_for(self._dispatch_messages(websocket_assistant),
                                       timeout=CONSTANTS.WS_PING_INTERVAL)
                return
            except asyncio.TimeoutError:
                await websocket_assistant.send(WSJSONRequest(payload={"type": "ping"}))

    async def _dispatch_messages(self, websocket_assistant: WSAssistant):
        valid_channels = self._get_messages_queue_keys()
        async for ws_response in websocket_assistant.iter_messages():
            for message in web_utils.decode_ws_frame(ws_response.data):
                channel = self._channel_originating_message(event_message=message)
                if channel in valid_channels:
                    self._message_queue[channel].put_nowait(message)

    def _channel_originating_message(self, event_message: Dict[str, Any]) -> str:
        channel = ""
        event_type = event_message.get("type")
        if event_type in ("error", "subscribe_denied", CONSTANTS.WS_BOOK_ERROR_EVENT):
            self.logger().error(f"Error in WS stream: {event_message}")
        elif int(event_message.get("outcome") or 0) != 0:
            pass
        elif event_type == CONSTANTS.WS_BOOK_SNAPSHOT_EVENT:
            channel = self._snapshot_messages_queue_key
        elif event_type == CONSTANTS.WS_BOOK_DELTA_EVENT:
            channel = self._diff_messages_queue_key
        elif event_type == CONSTANTS.WS_LAST_TRADE_EVENT:
            channel = self._trade_messages_queue_key
        return channel

    # ----- order book

    @staticmethod
    def _update_id(epoch: int, seq: int) -> int:
        return epoch * CONSTANTS.BOOK_EPOCH_SCALE + seq

    async def _tracked_pairs_of_market(self, market_id: str) -> List[Tuple[str, str]]:
        pairs = []
        for trading_pair in list(self._trading_pairs):
            pair_market, outcome = await self._connector.market_and_outcome(trading_pair)
            if pair_market == market_id:
                pairs.append((trading_pair, outcome))
        return pairs

    def _book_message(
        self, message_type: OrderBookMessageType, raw: Dict[str, Any], trading_pair: str, outcome: str,
        update_id: int, bids: Any, asks: Any,
    ) -> OrderBookMessage:
        pair_bids, pair_asks = outcome_levels(bids, asks, outcome)
        ts_ms = raw.get("ts")
        timestamp = float(ts_ms) * 1e-3 if ts_ms else self._time()
        return OrderBookMessage(
            message_type=message_type,
            content={"trading_pair": trading_pair, "update_id": update_id, "bids": pair_bids, "asks": pair_asks},
            timestamp=timestamp,
        )

    async def _request_market_book(self, market_id: str) -> Dict[str, Any]:
        rest_assistant = await self._api_factory.get_rest_assistant()
        return await rest_assistant.execute_request(
            url=web_utils.market_data_url(CONSTANTS.MARKET_BOOK_PATH_URL.format(market_id), domain=self._domain),
            method=RESTMethod.GET,
            throttler_limit_id=CONSTANTS.MARKET_BOOK_LIMIT_ID,
        )

    async def _order_book_snapshot(self, trading_pair: str) -> OrderBookMessage:
        market_id, outcome = await self._connector.market_and_outcome(trading_pair)
        book = await self._request_market_book(market_id)
        if book.get("type") != CONSTANTS.WS_BOOK_SNAPSHOT_EVENT:
            raise IOError(f"Order book of market {market_id} unavailable: {book}")
        update_id = self._update_id(int(book.get("epoch") or 0), int(book.get("seq") or 0))
        return self._book_message(OrderBookMessageType.SNAPSHOT, book, trading_pair, outcome, update_id,
                                  book.get("bids"), book.get("asks"))

    async def _parse_order_book_snapshot_message(self, raw_message: Dict[str, Any], message_queue: asyncio.Queue):
        market_id = str(raw_message.get("market") or "")
        if not market_id:
            return
        pairs = await self._tracked_pairs_of_market(market_id)
        # From here on there is no await until the held deltas are replayed, so the diff task
        # cannot see the new sequence number before they are.
        epoch, seq = int(raw_message.get("epoch") or 0), int(raw_message.get("seq") or 0)
        self._book_seq[market_id] = (epoch, seq)
        for trading_pair, outcome in pairs:
            message_queue.put_nowait(self._book_message(
                OrderBookMessageType.SNAPSHOT, raw_message, trading_pair, outcome, self._update_id(epoch, seq),
                raw_message.get("bids"), raw_message.get("asks")))
        held = self._pending_deltas.pop(market_id, None)
        diff_queue = self._diff_output_queue
        if not held or diff_queue is None:
            return
        for delta in held:
            if not self._apply_delta(market_id, delta, pairs, diff_queue):
                await self._resync(market_id)
                return

    async def _parse_order_book_diff_message(self, raw_message: Dict[str, Any], message_queue: asyncio.Queue):
        market_id = str(raw_message.get("market") or "")
        if not market_id:
            return
        self._diff_output_queue = message_queue
        pairs = await self._tracked_pairs_of_market(market_id)
        if market_id not in self._book_seq:
            # The snapshot is not applied yet (the other task may still be parsing it): hold the
            # delta until it is.
            held = self._pending_deltas.setdefault(market_id, deque())
            if len(held) >= CONSTANTS.BOOK_PENDING_DELTAS_MAX:
                held.clear()
                await self._resync(market_id)
                return
            held.append(raw_message)
            return
        if not self._apply_delta(market_id, raw_message, pairs, message_queue):
            await self._resync(market_id)

    def _apply_delta(self, market_id: str, raw_message: Dict[str, Any], pairs: List[Tuple[str, str]],
                     message_queue: asyncio.Queue) -> bool:
        """Applies one delta on top of the market's sequence number; False on a sequence gap."""
        epoch, last_seq = self._book_seq[market_id]
        seq = int(raw_message.get("seq") or 0)
        if seq <= last_seq:
            return True
        if seq != last_seq + 1:
            self.logger().info(f"Order book of {market_id} skipped from seq {last_seq} to {seq}; resyncing.")
            return False
        self._book_seq[market_id] = (epoch, seq)
        bids, asks = [], []
        for change in raw_message.get("changes") or []:
            if len(change) >= 3 and change[0] in ("bid", "ask"):
                (bids if change[0] == "bid" else asks).append(change[1:3])
        for trading_pair, outcome in pairs:
            message_queue.put_nowait(self._book_message(
                OrderBookMessageType.DIFF, raw_message, trading_pair, outcome, self._update_id(epoch, seq),
                bids, asks))
        return True

    async def _resync(self, market_id: str):
        """Drops the market's book state and asks for a fresh snapshot; deltas are held until it comes."""
        self._book_seq.pop(market_id, None)
        self._pending_deltas.pop(market_id, None)
        await self._send(CONSTANTS.WS_BOOK_RESYNC_METHOD, [self._topic(market_id)])

    # ----- trades

    async def _parse_trade_message(self, raw_message: Dict[str, Any], message_queue: asyncio.Queue):
        """
        Every fill is reported once, in YES terms: price of a YES share and the taker's direction
        (buy or sell YES). The NO pair sees the same trade at 1 - price in the opposite direction.
        """
        market_id = str(raw_message.get("market") or "")
        side = str(raw_message.get("side") or "")
        if not market_id or side not in ("buy", "sell"):
            return
        try:
            price = Decimal(str(raw_message["price"]))
            size = Decimal(str(raw_message["size"]))
        except Exception:
            return
        ts_ms = int(raw_message.get("ts") or self._time() * 1e3)
        trade_id = f"{market_id}-{ts_ms}-{next(self._trade_counter)}"
        for trading_pair, outcome in await self._tracked_pairs_of_market(market_id):
            yes = outcome == "YES"
            is_buy = (side == "buy") == yes
            message_queue.put_nowait(OrderBookMessage(
                message_type=OrderBookMessageType.TRADE,
                content={
                    "trade_id": trade_id,
                    "trading_pair": trading_pair,
                    "trade_type": float(TradeType.BUY.value) if is_buy else float(TradeType.SELL.value),
                    "update_id": ts_ms,
                    "price": str(price if yes else ONE - price),
                    "amount": str(size),
                },
                timestamp=ts_ms * 1e-3,
            ))
