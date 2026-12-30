import asyncio
import time
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from hummingbot.connector.exchange.slipway import slipway_constants as CONSTANTS
from hummingbot.core.data_type.common import TradeType
from hummingbot.core.data_type.order_book_message import OrderBookMessage, OrderBookMessageType
from hummingbot.core.data_type.order_book_tracker_data_source import OrderBookTrackerDataSource

if TYPE_CHECKING:
    from hummingbot.connector.exchange.slipway.slipway_exchange import SlipwayExchange


def parse_time(s: Optional[str]) -> float:
    """RFC 3339 with nanoseconds (as CometBFT writes it) to seconds."""
    if not s:
        return time.time()
    s = s.replace("Z", "+00:00")
    if "." in s:
        head, rest = s.split(".", 1)
        cut = max(rest.find("+"), rest.find("-"))
        frac, tz = (rest[:cut], rest[cut:]) if cut >= 0 else (rest, "")
        s = head + "." + (frac + "000000")[:6] + tz
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return time.time()


class SlipwayAPIOrderBookDataSource(OrderBookTrackerDataSource):
    """Slipway trades in one batch auction per market every block (about 2 seconds), so a REST snapshot of the
    book each block is the whole picture; there are no diffs to stream. Public trades are one per market per
    block (the clearing price and volume) with no taker side."""

    POLL_SECONDS = CONSTANTS.BLOCK_SECONDS

    def __init__(self, trading_pairs: List[str], connector: "SlipwayExchange"):
        super().__init__(trading_pairs)
        self._connector = connector
        self._last_trade_height: Dict[str, int] = {}
        self._last_price: Dict[str, Decimal] = {}

    async def get_last_traded_prices(self, trading_pairs: List[str], domain: Optional[str] = None) -> Dict[str, float]:
        return await self._connector.get_last_traded_prices(trading_pairs=trading_pairs)

    async def _order_book_snapshot(self, trading_pair: str) -> OrderBookMessage:
        market = await self._connector.exchange_symbol_associated_to_pair(trading_pair=trading_pair)
        book = await self._connector._api_get(path_url=CONSTANTS.BOOK_PATH, params={"market": market},
                                              limit_id=CONSTANTS.BOOK_PATH)
        now = time.time()

        def side(levels):
            return [[float(lv["price"]), float(Decimal(lv["quantity"]) / CONSTANTS.UNIT)] for lv in levels or []]

        return OrderBookMessage(OrderBookMessageType.SNAPSHOT, {
            "trading_pair": trading_pair,
            "update_id": int(now * 1e3),
            "bids": side(book.get("bids")),
            "asks": side(book.get("asks")),
        }, timestamp=now)

    async def _new_trades(self, trading_pair: str) -> List[OrderBookMessage]:
        market = await self._connector.exchange_symbol_associated_to_pair(trading_pair=trading_pair)
        res = await self._connector._api_get(path_url=CONSTANTS.TRADES_PATH, params={"market": market},
                                             limit_id=CONSTANTS.TRADES_PATH)
        trades = sorted(res.get("trades") or [], key=lambda t: int(t["height"]))
        first_look = trading_pair not in self._last_trade_height
        last = self._last_trade_height.get(trading_pair, 0)
        out = []
        for t in trades:
            h = int(t["height"])
            if h <= last:
                continue
            last = h
            price = Decimal(t["price"])
            prev = self._last_price.get(trading_pair)
            self._last_price[trading_pair] = price
            if first_look:
                continue  # don't replay history as new trades
            # A batch auction has no taker side: call an uptick a buy and a downtick a sell.
            side = TradeType.SELL if prev is not None and price < prev else TradeType.BUY
            out.append(OrderBookMessage(OrderBookMessageType.TRADE, {
                "trading_pair": trading_pair,
                "trade_type": float(side.value),
                "trade_id": str(h),
                "update_id": h,
                "price": float(price),
                "amount": float(Decimal(t["volume"]) / CONSTANTS.UNIT),
            }, timestamp=parse_time(t.get("time"))))
        self._last_trade_height[trading_pair] = last
        return out

    async def _poll_once(self):
        snapshots = self._message_queue[self._snapshot_messages_queue_key]
        trades = self._message_queue[self._trade_messages_queue_key]
        for pair in list(self._trading_pairs):
            snapshots.put_nowait(await self._order_book_snapshot(pair))
            for msg in await self._new_trades(pair):
                trades.put_nowait(msg)

    async def listen_for_subscriptions(self):
        """Polls the book and recent trades once a block."""
        while True:
            try:
                await self._poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                self.logger().warning("Slipway order book poll failed; retrying.", exc_info=True)
            await self._sleep(self.POLL_SECONDS)

    async def _parse_order_book_snapshot_message(self, raw_message: Any, message_queue: asyncio.Queue):
        message_queue.put_nowait(raw_message)  # already an OrderBookMessage

    async def _parse_trade_message(self, raw_message: Any, message_queue: asyncio.Queue):
        message_queue.put_nowait(raw_message)

    async def _parse_order_book_diff_message(self, raw_message: Any, message_queue: asyncio.Queue):
        pass  # never sent: every update is a full snapshot

    async def _connected_websocket_assistant(self):
        raise NotImplementedError  # not used: listen_for_subscriptions polls REST

    async def _subscribe_channels(self, ws):
        raise NotImplementedError

    async def subscribe_to_trading_pair(self, trading_pair: str) -> bool:
        self.add_trading_pair(trading_pair)
        return True

    async def unsubscribe_from_trading_pair(self, trading_pair: str) -> bool:
        self.remove_trading_pair(trading_pair)
        return True
