import asyncio
import copy
import re
import time
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any, Callable, Dict, List, Optional, Tuple

from bidict import bidict

from hummingbot.connector.constants import s_decimal_0, s_decimal_NaN
from hummingbot.connector.exchange.predictasiax import (
    predictasiax_constants as CONSTANTS,
    predictasiax_web_utils as web_utils,
)
from hummingbot.connector.exchange.predictasiax.predictasiax_api_order_book_data_source import (
    PredictasiaxAPIOrderBookDataSource,
)
from hummingbot.connector.exchange.predictasiax.predictasiax_api_user_stream_data_source import (
    PredictasiaxAPIUserStreamDataSource,
)
from hummingbot.connector.exchange.predictasiax.predictasiax_auth import PredictasiaxAuth
from hummingbot.connector.exchange.predictasiax.predictasiax_order_entry import PredictasiaxOrderEntry
from hummingbot.connector.exchange_py_base import ExchangePyBase
from hummingbot.connector.trading_rule import TradingRule
from hummingbot.connector.utils import combine_to_hb_trading_pair
from hummingbot.core.api_throttler.data_types import RateLimit
from hummingbot.core.data_type.common import OrderType, TradeType
from hummingbot.core.data_type.in_flight_order import InFlightOrder, OrderState, OrderUpdate, TradeUpdate
from hummingbot.core.data_type.order_book_tracker_data_source import OrderBookTrackerDataSource
from hummingbot.core.data_type.trade_fee import TokenAmount, TradeFeeBase
from hummingbot.core.data_type.user_stream_tracker_data_source import UserStreamTrackerDataSource
from hummingbot.core.utils.estimate_fee import build_trade_fee
from hummingbot.core.web_assistant.auth import AuthBase
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory

FILL_EPSILON = Decimal("0.0000001")
ORDER_ROWS_TTL = 1.0


class PredictasiaxExchange(ExchangePyBase):
    """
    PredictAsiaX binary prediction markets. Every market has two outcome shares, YES and NO, each
    priced between 0 and 1 USDT and paying 1 USDT if the outcome happens. Each outcome is a spot
    trading pair against USDT: buying the base buys shares of that outcome, selling sells shares
    the account holds.
    """

    # Account events only trigger a REST refresh, so polling stays frequent while the stream is up.
    LONG_POLL_INTERVAL = 15.0

    web_utils = web_utils

    def __init__(
        self,
        predictasiax_api_key: str,
        balance_asset_limit: Optional[Dict[str, Dict[str, Decimal]]] = None,
        rate_limits_share_pct: Decimal = Decimal("100"),
        trading_pairs: Optional[List[str]] = None,
        trading_required: bool = True,
        domain: str = CONSTANTS.DEFAULT_DOMAIN,
    ):
        self._api_key = predictasiax_api_key
        self._domain = domain
        self._trading_required = trading_required
        self._trading_pairs = trading_pairs
        self._open_order_rows: Optional[Tuple[float, Dict[str, Dict[str, Any]]]] = None
        self._order_rows_by_id: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._order_rows_lock = asyncio.Lock()
        self._paf_bps: Tuple[Decimal, Decimal, Decimal] = (
            CONSTANTS.PAF_BASE_BPS, CONSTANTS.PAF_FLOOR_BPS, CONSTANTS.PAF_CEILING_BPS)
        self._placement_reports: Dict[str, Dict[str, Any]] = {}
        # client order id -> (trading pair, rule, relaxed rule) while a relaxed rule is in place
        self._relaxed_rules: Dict[str, Tuple[str, TradingRule, TradingRule]] = {}
        super().__init__(balance_asset_limit, rate_limits_share_pct)
        # Balances are read over REST: orders placed since the last read are taken off them.
        self.real_time_balance_update = False
        # Orders and cancels go on the signed-in WebSocket when the key may use it (builder
        # accounts), and over REST otherwise; see PredictasiaxOrderEntry.
        self._order_entry: Optional[PredictasiaxOrderEntry] = (
            PredictasiaxOrderEntry(self._web_assistants_factory, self._throttler, domain=self._domain)
            if trading_required else None)

    @staticmethod
    def base_asset_for(market_id: str, outcome: str) -> str:
        return re.sub(r"[^A-Za-z0-9]", "_", market_id).upper() + "_" + outcome

    @property
    def name(self) -> str:
        return CONSTANTS.EXCHANGE_NAME

    @property
    def authenticator(self) -> AuthBase:
        return PredictasiaxAuth(api_key=self._api_key)

    @property
    def rate_limits_rules(self) -> List[RateLimit]:
        return CONSTANTS.RATE_LIMITS

    @property
    def domain(self) -> str:
        return self._domain

    @property
    def client_order_id_max_length(self) -> int:
        return CONSTANTS.MAX_ORDER_ID_LEN

    @property
    def client_order_id_prefix(self) -> str:
        return CONSTANTS.HBOT_ORDER_ID_PREFIX

    @property
    def trading_rules_request_path(self) -> str:
        return CONSTANTS.MARKETS_PATH_URL

    @property
    def trading_pairs_request_path(self) -> str:
        return CONSTANTS.MARKETS_PATH_URL

    @property
    def check_network_request_path(self) -> str:
        return CONSTANTS.HEALTH_PATH_URL

    @property
    def trading_pairs(self) -> List[str]:
        return self._trading_pairs

    @property
    def is_cancel_request_in_exchange_synchronous(self) -> bool:
        return True

    @property
    def is_trading_required(self) -> bool:
        return self._trading_required

    def supported_order_types(self) -> List[OrderType]:
        return [OrderType.LIMIT, OrderType.LIMIT_MAKER, OrderType.MARKET]

    # ----- symbols and markets -----

    async def market_and_outcome(self, trading_pair: str) -> Tuple[str, str]:
        symbol = await self.exchange_symbol_associated_to_pair(trading_pair=trading_pair)
        market_id, outcome = symbol.rsplit(CONSTANTS.SYMBOL_SEPARATOR, 1)
        return market_id, outcome

    async def _read_pages(
        self,
        path_url: str,
        params: Dict[str, Any],
        items_key: str,
        is_auth_required: bool = False,
        enough: Optional[Callable[[List[Dict[str, Any]]], bool]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Every item of a keyset-paged list: `next_cursor` is passed back as `cursor` until it is
        null (market list: `page.next_cursor`). Stops early once `enough(items)` is true. A cursor
        the server already returned ends the read, so a server fault cannot loop it forever.
        """
        items: List[Dict[str, Any]] = []
        seen = set()
        cursor = None
        while True:
            page_params = dict(params, cursor=cursor) if cursor else dict(params)
            response = await self._api_get(path_url=path_url, params=page_params,
                                           is_auth_required=is_auth_required, limit_id=path_url)
            data = web_utils.response_data(response) or {}
            items.extend(data.get(items_key) or [])
            cursor = data.get("next_cursor") or (data.get("page") or {}).get("next_cursor")
            if not cursor or (enough is not None and enough(items)):
                return items
            if cursor in seen:
                self.logger().warning(f"{path_url} returned cursor {cursor} twice; stopped reading it.")
                return items
            seen.add(cursor)

    async def fetch_all_markets(self) -> List[Dict[str, Any]]:
        return await self._read_pages(CONSTANTS.MARKETS_PATH_URL, {"limit": CONSTANTS.MARKETS_PAGE_LIMIT}, "markets")

    async def _make_trading_pairs_request(self) -> Any:
        return {"markets": await self.fetch_all_markets()}

    async def _make_trading_rules_request(self) -> Any:
        return {"markets": await self.fetch_all_markets()}

    async def _make_network_check_request(self):
        await self._api_get(path_url=CONSTANTS.HEALTH_PATH_URL, limit_id=CONSTANTS.HEALTH_PATH_URL)

    def _initialize_trading_pair_symbols_from_exchange_info(self, exchange_info: Dict[str, Any]):
        mapping = bidict()
        for market in exchange_info.get("markets", []):
            market_id = str(market.get("id") or "")
            if not market_id:
                continue
            for outcome in CONSTANTS.OUTCOMES:
                symbol = f"{market_id}{CONSTANTS.SYMBOL_SEPARATOR}{outcome}"
                trading_pair = combine_to_hb_trading_pair(self.base_asset_for(market_id, outcome),
                                                          CONSTANTS.QUOTE_ASSET)
                if trading_pair in mapping.inverse:
                    self.logger().warning(
                        f"Market {market_id} maps to trading pair {trading_pair}, already used by "
                        f"{mapping.inverse[trading_pair]}. Skipping it.")
                    continue
                mapping[symbol] = trading_pair
        self._set_trading_pair_symbol_map(mapping)

    async def _format_trading_rules(self, exchange_info_dict: Dict[str, Any]) -> List[TradingRule]:
        rules = []
        for market in exchange_info_dict.get("markets", []):
            if str(market.get("status") or "").lower() != "open":
                continue
            for outcome in CONSTANTS.OUTCOMES:
                symbol = f"{market.get('id')}{CONSTANTS.SYMBOL_SEPARATOR}{outcome}"
                try:
                    trading_pair = await self.trading_pair_associated_to_exchange_symbol(symbol=symbol)
                except KeyError:
                    continue
                rules.append(TradingRule(
                    trading_pair,
                    min_order_size=CONSTANTS.SIZE_QUANTUM,
                    min_price_increment=CONSTANTS.FINE_TICK,
                    min_base_amount_increment=CONSTANTS.SIZE_QUANTUM,
                    min_notional_size=CONSTANTS.MIN_ORDER_NOTIONAL,
                ))
        return rules

    def get_order_price_quantum(self, trading_pair: str, price: Decimal) -> Decimal:
        if CONSTANTS.COARSE_TICK_LOW <= price <= CONSTANTS.COARSE_TICK_HIGH:
            return CONSTANTS.COARSE_TICK
        return CONSTANTS.FINE_TICK

    def quantize_order_price(self, trading_pair: str, price: Decimal) -> Decimal:
        if price.is_nan():
            return price
        quantum = self.get_order_price_quantum(trading_pair, price)
        quantized = (price / quantum).to_integral_value(rounding=ROUND_FLOOR) * quantum
        return min(max(quantized, CONSTANTS.MIN_PRICE), CONSTANTS.MAX_PRICE)

    # ----- errors -----

    def _is_request_exception_related_to_time_synchronizer(self, request_exception: Exception) -> bool:
        return False

    def _is_order_not_found_during_status_update_error(self, status_update_exception: Exception) -> bool:
        return "ORDER_NOT_FOUND" in str(status_update_exception)

    def _is_order_not_found_during_cancelation_error(self, cancelation_exception: Exception) -> bool:
        return "ORDER_NOT_FOUND" in str(cancelation_exception)

    async def _update_time_synchronizer(self, pass_on_non_cancelled_error: bool = False):
        # API keys are sent as bearer tokens; requests carry no client timestamp to synchronize.
        pass

    # ----- orders -----

    def _taker_price(self, trading_pair: str, is_buy: bool, amount: Decimal) -> Decimal:
        """
        Worst price needed to fill `amount` against the local book, as the bound of an ioc order.
        Without one the order is not sent: any other bound would let it fill at any price.
        """
        try:
            result = self.get_price_for_volume(trading_pair, is_buy, amount)
            price = Decimal(str(result.result_price))
        except Exception:
            price = s_decimal_NaN
        if not price.is_finite() or price <= 0:
            raise ValueError(f"No price for a market order of {amount} {trading_pair}: "
                             f"the order book is not ready or has no price for that size")
        rounding = ROUND_CEILING if is_buy else ROUND_FLOOR
        price = price.quantize(CONSTANTS.TAKER_PRICE_QUANTUM, rounding=rounding)
        return min(max(price, CONSTANTS.MIN_PRICE), CONSTANTS.MAX_PRICE)

    def _sells_whole_position(self, trading_pair: str, amount: Decimal) -> bool:
        """Same rule as the platform (orderRouter sellsAll): the SELL takes everything sellable."""
        sellable = self.get_available_balance(trading_pair.split("-")[0])
        return sellable > 0 and amount >= sellable - CONSTANTS.SIZE_QUANTUM

    async def _create_order(
        self,
        trade_type: TradeType,
        order_id: str,
        trading_pair: str,
        amount: Decimal,
        order_type: OrderType,
        price: Optional[Decimal] = None,
        **kwargs,
    ):
        if order_type is OrderType.MARKET and (price is None or not price.is_finite() or price <= 0):
            # The ioc bound a market order is sent with is the price its notional is checked at,
            # here and on the platform.
            try:
                price = self._taker_price(trading_pair, trade_type is TradeType.BUY, amount)
            except ValueError as e:
                # Tracked and failed, as the base class does with an order it does not send, so that
                # the strategy hears of it.
                self.logger().warning(f"Order {order_id} is not sent. {e}")
                self.start_tracking_order(
                    order_id=order_id, exchange_order_id=None, trading_pair=trading_pair, trade_type=trade_type,
                    price=s_decimal_NaN, amount=amount, order_type=order_type, **kwargs)
                self._update_order_after_failure(order_id=order_id, trading_pair=trading_pair, exception=e)
                return
        rule = self._trading_rules.get(trading_pair)
        if (rule is not None and trade_type is TradeType.SELL and rule.min_notional_size > s_decimal_0
                and self._sells_whole_position(trading_pair, amount)):
            # The platform admits a SELL of the whole sellable position below the minimum
            # notional; the rule is relaxed for this order's checks only. The base class runs those
            # checks without awaiting anything, and the rule is put back before the order is sent
            # (in _place_order_and_process_update), so no other order is ever checked against it.
            relaxed = copy.copy(rule)
            relaxed.min_notional_size = s_decimal_0
            self._relaxed_rules[order_id] = (trading_pair, rule, relaxed)
            self._trading_rules[trading_pair] = relaxed
            try:
                await super()._create_order(trade_type, order_id, trading_pair, amount, order_type, price, **kwargs)
            finally:
                self._restore_trading_rule(order_id)
            return
        await super()._create_order(trade_type, order_id, trading_pair, amount, order_type, price, **kwargs)

    def _restore_trading_rule(self, order_id: str):
        entry = self._relaxed_rules.pop(order_id, None)
        if entry is None:
            return
        trading_pair, rule, relaxed = entry
        if self._trading_rules.get(trading_pair) is relaxed:
            self._trading_rules[trading_pair] = rule

    async def _place_order(
        self,
        order_id: str,
        trading_pair: str,
        amount: Decimal,
        trade_type: TradeType,
        order_type: OrderType,
        price: Decimal,
        **kwargs,
    ) -> Tuple[str, float]:
        market_id, outcome = await self.market_and_outcome(trading_pair)
        is_buy = trade_type is TradeType.BUY
        body: Dict[str, Any] = {
            "market_id": market_id,
            "side": outcome.lower(),
            "action": "buy" if is_buy else "sell",
            "size": str(amount),
            "client_order_id": order_id,
        }
        if order_type is OrderType.MARKET:
            # A market order on the platform never funds a new share pair against bids of the
            # other outcome; an ioc order with a price bound does, and takes the same liquidity.
            body["order_type"] = "ioc"
            if price is None or not price.is_finite() or price <= 0:
                price = self._taker_price(trading_pair, is_buy, amount)
            body["price"] = str(price)
        else:
            body["order_type"] = "post_only" if order_type is OrderType.LIMIT_MAKER else "limit"
            body["price"] = str(price)
        ack = await self._order_entry.place(body) if self._order_entry is not None else None
        if ack is not None:
            report = await self._order_ack_report(order_id, ack)
        else:
            report = await self._post_order(order_id, body)
        status = self._checked_status(order_id, report)
        exchange_order_id = report.get("order_id")
        for _ in range(CONSTANTS.DUPLICATE_RESEND_ATTEMPTS):
            if exchange_order_id or status != "DUPLICATE":
                break
            # The order was placed by an earlier attempt, but the exchange did not name it this
            # time. A repeat with the same client order id never places a second order and is
            # answered with the order placed for it.
            await self._sleep(CONSTANTS.DUPLICATE_RESEND_DELAY)
            report = await self._post_order(order_id, body)
            status = self._checked_status(order_id, report)
            exchange_order_id = report.get("order_id")
        if not exchange_order_id and status == "DUPLICATE":
            exchange_order_id = await self._find_order_placed_earlier(order_id)
        if exchange_order_id and report.get("nway_mint_fills"):
            report = await self._with_listed_fills(str(exchange_order_id), report)
        if not exchange_order_id:
            raise IOError(f"Error submitting order {order_id}: no order id in {report}")
        self._placement_reports[order_id] = report
        return str(exchange_order_id), self.current_timestamp

    async def _post_order(self, order_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        response = await self._api_post(
            path_url=CONSTANTS.ORDERS_PATH_URL,
            data=body,
            is_auth_required=True,
            limit_id=CONSTANTS.ORDER_CREATE_LIMIT_ID,
            headers={"Idempotency-Key": order_id},
        )
        report = web_utils.response_data(response)
        if not isinstance(report, dict):
            raise IOError(f"Error submitting order {order_id}: {response}")
        if response.get("ok") is False:
            raise IOError(f"Order {order_id} rejected: {report.get('reject_reason') or report}")
        return report

    @staticmethod
    def _checked_status(order_id: str, report: Dict[str, Any]) -> str:
        status = str(report.get("status") or "").upper()
        if report.get("ok") is False or status == "REJECTED":
            raise IOError(f"Order {order_id} rejected: {report.get('reject_reason') or report}")
        return status

    async def _order_ack_report(self, order_id: str, ack: Dict[str, Any]) -> Dict[str, Any]:
        """
        An order_ack as a placement report. The ack gives the size the order filled on arrival and
        the trade ids of those fills; their prices and fees are read from the account's fills.
        """
        if ack.get("ok") is not True:
            error = ack.get("error") or {}
            raise IOError(f"Order {order_id} rejected: {error.get('code')}: {error.get('message')}")
        report = dict(ack.get("data") or {})
        exchange_order_id = report.get("order_id")
        filled = Decimal(str(report.get("filled_size") or 0))
        if exchange_order_id and filled > 0:
            trade_ids = [str(t) for t in report.get("trade_ids") or [] if t]
            report["fills"] = await self._arrival_fills(str(exchange_order_id), filled, trade_ids)
        return report

    async def _with_listed_fills(self, exchange_order_id: str, report: Dict[str, Any]) -> Dict[str, Any]:
        """
        In a market with several outcomes an order may also fill together with orders of all the other
        outcomes. The placement report gives the size and trade ids of such fills without their price,
        so all fills made on arrival are read from the account's fills instead.
        """
        parts = (report.get("fills") or []) + (report.get("mint_fills") or [])
        together = report["nway_mint_fills"]
        filled = (sum(Decimal(str(f.get("size") or 0)) for f in parts)
                  + sum(Decimal(str(f.get("fill_size") or 0)) for f in together))
        trade_ids = ([str(f["trade_id"]) for f in parts if f.get("trade_id")]
                     + [str(t) for f in together for t in f.get("trade_ids") or [] if t])
        fills = await self._arrival_fills(exchange_order_id, filled, trade_ids)
        return {**report, "fills": fills, "mint_fills": []}

    async def _arrival_fills(self, exchange_order_id: str, filled: Decimal,
                             trade_ids: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """
        The fills the order made on arrival, read once each trade id of the order_ack is listed
        (or after FILLS_ATTEMPTS reads); the fills list names a fill by the same trade id. An ack
        without trade ids falls back to the order's taker fills, read until they add up to `filled`
        (an order takes liquidity only when it arrives, so every taker fill of it is one of these).
        """
        wanted = set(trade_ids or [])
        fills: List[Dict[str, Any]] = []
        for attempt in range(CONSTANTS.FILLS_ATTEMPTS):
            if attempt:
                await self._sleep(CONSTANTS.FILLS_RETRY_DELAY)
            try:
                rows = await self._order_fills(exchange_order_id)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.logger().warning(f"Fills of order {exchange_order_id} not read ({e}).")
                continue
            fills = [f for f in rows if str(f.get("role") or "").lower() == "taker" and f.get("trade_id")]
            if wanted:
                fills = [f for f in fills if str(f["trade_id"]) in wanted]
                if {str(f["trade_id"]) for f in fills} >= wanted:
                    return fills
            elif sum(Decimal(str(f.get("size") or 0)) for f in fills) >= filled - FILL_EPSILON:
                return fills
        # The rest are read from the fills list when the order status shows them (see
        # _all_trade_updates_for_order).
        self.logger().warning(f"Fills of order {exchange_order_id} not all listed yet "
                              f"({len(fills)} listed); the rest are read on the next order update.")
        return fills

    async def _order_fills(
        self, exchange_order_id: str, enough: Optional[Callable[[List[Dict[str, Any]]], bool]] = None,
    ) -> List[Dict[str, Any]]:
        """The fills of one order listed by GET /v1/fills (newest first), with role, price and fee."""
        rows = await self._read_pages(
            CONSTANTS.FILLS_PATH_URL, {"order_id": exchange_order_id, "limit": CONSTANTS.FILLS_PAGE_LIMIT},
            "fills", is_auth_required=True, enough=enough)
        return [f for f in rows if str(f.get("order_id") or exchange_order_id) == exchange_order_id]

    async def _place_order_and_process_update(self, order: InFlightOrder, **kwargs) -> str:
        self._restore_trading_rule(order.client_order_id)
        exchange_order_id, update_timestamp = await self._place_order(
            order_id=order.client_order_id,
            trading_pair=order.trading_pair,
            amount=order.amount,
            trade_type=order.trade_type,
            order_type=order.order_type,
            price=order.price,
            **kwargs,
        )
        exchange_order_id = str(exchange_order_id)
        # The creation is processed before the fills the order made on arrival, so the created
        # event always precedes the order's fill events.
        if order.is_pending_create:
            await self._order_tracker._process_order_update(OrderUpdate(
                client_order_id=order.client_order_id,
                exchange_order_id=exchange_order_id,
                trading_pair=order.trading_pair,
                update_timestamp=update_timestamp,
                new_state=OrderState.OPEN,
            ))
        report = self._placement_reports.pop(order.client_order_id, None)
        if report is not None:
            self._process_placement_report(order, exchange_order_id, report)
        return exchange_order_id

    def _process_placement_report(self, order: InFlightOrder, exchange_order_id: str, report: Dict[str, Any]):
        """Fills made when the order arrived: it was the taker of each, at the prices reported."""
        fills = ([(fill, False) for fill in report.get("fills") or []]
                 + [(fill, True) for fill in report.get("mint_fills") or []])
        for fill, is_pair_fill in fills:
            size = Decimal(str(fill.get("size") or 0))
            price = Decimal(str(fill.get("price") or 0))
            if size <= 0 or not fill.get("trade_id"):
                continue
            # Fills read from /v1/fills carry the fee charged; placement reports leave it to the curve.
            fee = Decimal(str(fill["fee_usdt"])) if fill.get("fee_usdt") is not None else None
            timestamp = fill.get("executed_at_ms")
            self._order_tracker.process_trade_update(self._trade_update(
                order, exchange_order_id, str(fill["trade_id"]), size, price, is_taker=True, is_pair_fill=is_pair_fill,
                fee_amount=fee, timestamp=timestamp * 1e-3 if isinstance(timestamp, (int, float)) else None))
        status = str(report.get("status") or "").upper()
        new_state = CONSTANTS.ORDER_STATE.get(status)
        if new_state is not None and new_state != OrderState.OPEN:
            self._order_tracker.process_order_update(OrderUpdate(
                client_order_id=order.client_order_id,
                exchange_order_id=exchange_order_id,
                trading_pair=order.trading_pair,
                update_timestamp=self.current_timestamp,
                new_state=new_state,
            ))

    async def _find_order_placed_earlier(self, client_order_id: str) -> Optional[str]:
        """
        The order an earlier attempt placed with `client_order_id`, read with
        GET /v1/orders?client_order_id= (an exact lookup of the account's own orders). Only a row
        naming that client order id is taken; the row may take a moment to be listed.
        """
        for attempt in range(CONSTANTS.DUPLICATE_LOOKUP_ATTEMPTS):
            if attempt:
                await self._sleep(CONSTANTS.DUPLICATE_RESEND_DELAY)
            rows = await self._read_pages(
                CONSTANTS.ORDERS_PATH_URL,
                {"client_order_id": client_order_id, "limit": CONSTANTS.ORDERS_PAGE_LIMIT},
                "orders", is_auth_required=True)
            ids = {str(r["id"]) for r in rows
                   if r.get("id") and str(r.get("client_order_id") or "") == client_order_id}
            if len(ids) == 1:
                return ids.pop()
        return None

    async def _place_cancel(self, order_id: str, tracked_order: InFlightOrder):
        exchange_order_id = await tracked_order.get_exchange_order_id()
        ack = await self._order_entry.cancel(exchange_order_id) if self._order_entry is not None else None
        if ack is not None:
            result = ack.get("data") or {}
            if ack.get("ok") is not True and not result:
                error = ack.get("error") or {}
                raise IOError(f"Cancel of order {order_id} refused: {error.get('code')}: {error.get('message')}")
            if result.get("cancelled"):
                return True
            current = str(result.get("status") or "").upper()
            if current in ("CANCELLED", "CANCELED", "EXPIRED"):
                return True
            if current == "NOT_FOUND":
                raise IOError(f"ORDER_NOT_FOUND: order {order_id} ({exchange_order_id}) is unknown to the exchange")
            return False
        response = await self._api_delete(
            path_url=CONSTANTS.ORDER_PATH_URL.format(exchange_order_id),
            is_auth_required=True,
            limit_id=CONSTANTS.ORDER_CANCEL_LIMIT_ID,
        )
        result = web_utils.response_data(response) or {}
        if result.get("cancelled"):
            return True
        current = str(result.get("current_status") or "").upper()
        if current in ("CANCELLED", "CANCELED", "EXPIRED"):
            return True
        if current == "NOT_FOUND":
            raise IOError(f"ORDER_NOT_FOUND: order {order_id} ({exchange_order_id}) is unknown to the exchange")
        return False

    async def _open_rows(self) -> Dict[str, Dict[str, Any]]:
        """
        The account's resting orders by exchange order id. One read serves every order polled
        within ORDER_ROWS_TTL seconds of its end. Its length depends on how many orders rest, not
        on how many the account has placed.
        """
        async with self._order_rows_lock:
            if self._open_order_rows is not None and self._time() - self._open_order_rows[0] < ORDER_ROWS_TTL:
                return self._open_order_rows[1]
            rows = await self._read_pages(
                CONSTANTS.ORDERS_PATH_URL,
                {"status": CONSTANTS.OPEN_ORDER_STATUSES, "limit": CONSTANTS.ORDERS_PAGE_LIMIT},
                "orders", is_auth_required=True)
            by_id = {str(row.get("id")): row for row in rows}
            self._open_order_rows = (self._time(), by_id)
            return by_id

    async def _order_row(self, order: InFlightOrder) -> Optional[Dict[str, Any]]:
        order_id = order.exchange_order_id
        if order_id is None:
            return None
        row = (await self._open_rows()).get(order_id)
        if row is not None:
            return row
        # Not resting (filled, cancelled, or placed after the list was read): one read by id, which
        # returns the order at any stage of its life. The fills and the status of one poll share it.
        cached = self._order_rows_by_id.get(order_id)
        if cached is not None and self._time() - cached[0] < ORDER_ROWS_TTL:
            return cached[1]
        try:
            response = await self._api_get(
                path_url=CONSTANTS.ORDER_PATH_URL.format(order_id),
                is_auth_required=True,
                limit_id=CONSTANTS.ORDERS_PATH_URL,
            )
        except IOError as e:
            if "HTTP status is 404" in str(e):
                return None
            raise
        row = web_utils.response_data(response)
        if not isinstance(row, dict) or str(row.get("id")) != order_id:
            return None
        now = self._time()
        self._order_rows_by_id = {key: value for key, value in self._order_rows_by_id.items()
                                  if now - value[0] < ORDER_ROWS_TTL}
        self._order_rows_by_id[order_id] = (now, row)
        return row

    @staticmethod
    def _row_timestamp(row: Dict[str, Any], fallback: float) -> float:
        for key in ("updated_at_ms", "created_at_ms"):
            value = row.get(key)
            if isinstance(value, (int, float)) and value > 0:
                return value * 1e-3
        return fallback

    async def _request_order_status(self, tracked_order: InFlightOrder) -> OrderUpdate:
        if tracked_order.exchange_order_id is None:
            return OrderUpdate(
                client_order_id=tracked_order.client_order_id,
                trading_pair=tracked_order.trading_pair,
                update_timestamp=self.current_timestamp,
                new_state=tracked_order.current_state,
            )
        row = await self._order_row(tracked_order)
        if row is None:
            raise IOError(f"ORDER_NOT_FOUND: order {tracked_order.client_order_id} "
                          f"({tracked_order.exchange_order_id}) is not one of the account's orders")
        status = str(row.get("status") or "").upper()
        new_state = CONSTANTS.ORDER_STATE.get(status, tracked_order.current_state)
        return OrderUpdate(
            client_order_id=tracked_order.client_order_id,
            exchange_order_id=tracked_order.exchange_order_id,
            trading_pair=tracked_order.trading_pair,
            update_timestamp=self._row_timestamp(row, self.current_timestamp),
            new_state=new_state,
        )

    async def _all_trade_updates_for_order(self, order: InFlightOrder) -> List[TradeUpdate]:
        """
        The order's fills as listed by GET /v1/fills, with the price, role and fee of each. The
        fills list is read only when the order itself shows more filled than the tracker has seen;
        fills already processed are recognized by their trade id.
        """
        row = await self._order_row(order)
        if row is None:
            return []
        filled = Decimal(str(row.get("filled_size") or 0))
        if filled - order.executed_amount_base <= FILL_EPSILON:
            return []
        missing = filled - order.executed_amount_base
        known = set(order.order_fills)

        def enough(rows: List[Dict[str, Any]]) -> bool:
            # Fills are listed newest first: stop once the new ones add up to what is missing.
            new = sum(Decimal(str(r.get("size") or 0)) for r in rows
                      if r.get("trade_id") and str(r["trade_id"]) not in known
                      and str(r.get("order_id") or order.exchange_order_id) == order.exchange_order_id)
            return new >= missing - FILL_EPSILON

        updates = []
        for fill in await self._order_fills(order.exchange_order_id, enough=enough):
            size = Decimal(str(fill.get("size") or 0))
            price = Decimal(str(fill.get("price") or 0))
            if size <= 0 or price <= 0 or not fill.get("trade_id"):
                continue
            fee = Decimal(str(fill["fee_usdt"])) if fill.get("fee_usdt") is not None else None
            timestamp = fill.get("executed_at_ms")
            updates.append(self._trade_update(
                order, order.exchange_order_id, str(fill["trade_id"]), size, price,
                is_taker=str(fill.get("role") or "").lower() == "taker", fee_amount=fee,
                timestamp=timestamp * 1e-3 if isinstance(timestamp, (int, float)) else None))
        return updates

    def _trade_update(self, order: InFlightOrder, exchange_order_id: str, trade_id: str, size: Decimal,
                      price: Decimal, is_taker: bool, timestamp: Optional[float] = None,
                      is_pair_fill: bool = False, fee_amount: Optional[Decimal] = None) -> TradeUpdate:
        quote_amount = size * price
        if fee_amount is None and is_taker:
            fee_amount = quote_amount * self.taker_fee_rate(price, is_pair_fill=is_pair_fill)
        # The fee charged, when the exchange reports it, whatever the role; resting orders pay none.
        flat_fees = ([TokenAmount(token=CONSTANTS.QUOTE_ASSET, amount=fee_amount)]
                     if fee_amount is not None and (is_taker or fee_amount > 0) else [])
        fee = TradeFeeBase.new_spot_fee(
            fee_schema=self.trade_fee_schema(),
            trade_type=order.trade_type,
            flat_fees=flat_fees,
        )
        return TradeUpdate(
            trade_id=trade_id,
            client_order_id=order.client_order_id,
            exchange_order_id=exchange_order_id,
            trading_pair=order.trading_pair,
            fee=fee,
            fill_base_amount=size,
            fill_quote_amount=quote_amount,
            fill_price=price,
            fill_timestamp=timestamp if timestamp is not None else self.current_timestamp,
        )

    # ----- fees -----

    def _get_fee(
        self,
        base_currency: str,
        quote_currency: str,
        order_type: OrderType,
        order_side: TradeType,
        amount: Decimal,
        price: Decimal = s_decimal_NaN,
        is_maker: Optional[bool] = None,
    ) -> TradeFeeBase:
        is_maker = is_maker or (order_type is OrderType.LIMIT_MAKER)
        if is_maker:
            return build_trade_fee(
                self.name,
                is_maker,
                base_currency=base_currency,
                quote_currency=quote_currency,
                order_type=order_type,
                order_side=order_side,
                amount=amount,
                price=price,
            )
        return TradeFeeBase.new_spot_fee(
            fee_schema=self.trade_fee_schema(),
            trade_type=order_side,
            percent=self.taker_fee_rate(price),
        )

    def taker_fee_rate(self, price: Decimal, is_pair_fill: bool = False) -> Decimal:
        """Taker fee as a fraction of the fill notional at fill price `price`, before account discounts."""
        base, floor, ceiling = self._paf_bps
        if price is None or not price.is_finite() or not (s_decimal_0 < price < 1):
            bps = ceiling
        else:
            bps = min(max(base * 4 * price * (1 - price), floor), ceiling)
        rate = bps / Decimal("10000")
        return rate / 2 if is_pair_fill else rate

    async def _update_trading_fees(self):
        """Reads the published taker fee curve; the last values read stay in use if it fails."""
        try:
            symbols = list((await self.trading_pair_symbol_map()).keys())
            if not symbols:
                return
            market_id = symbols[0].rsplit(CONSTANTS.SYMBOL_SEPARATOR, 1)[0]
            response = await self._api_get(
                path_url=CONSTANTS.FEES_ESTIMATE_PATH_URL,
                params={"market_id": market_id, "price": "0.5", "size": "2"},
                is_auth_required=True,
                limit_id=CONSTANTS.FEES_ESTIMATE_PATH_URL,
            )
            paf = (web_utils.response_data(response) or {}).get("paf") or {}
            values = tuple(Decimal(str(paf[k])) for k in ("base_bps", "floor_bps", "ceiling_bps"))
        except asyncio.CancelledError:
            raise
        except Exception:
            self.logger().warning("Could not read the platform fee curve; keeping the last values.", exc_info=True)
            return
        base, floor, ceiling = values
        if s_decimal_0 <= floor <= ceiling and base >= 0:
            self._paf_bps = (base, floor, ceiling)

    # ----- balances -----

    async def _open_sell_commitments(self) -> Dict[Tuple[str, str], Decimal]:
        """Shares the account has offered in resting sell orders, by (market, outcome)."""
        committed: Dict[Tuple[str, str], Decimal] = {}
        rows = await self._read_pages(
            CONSTANTS.ORDERS_PATH_URL, {"status": CONSTANTS.OPEN_ORDER_STATUSES, "limit": CONSTANTS.ORDERS_PAGE_LIMIT},
            "orders", is_auth_required=True)
        for row in rows:
            if str(row.get("action") or "").upper() != "SELL":
                continue
            key = (str(row.get("market_id")), str(row.get("side") or "").upper())
            remaining = Decimal(str(row.get("size") or 0)) - Decimal(str(row.get("filled_size") or 0))
            committed[key] = committed.get(key, s_decimal_0) + max(remaining, s_decimal_0)
        return committed

    async def _update_balances(self):
        balance_response, positions_response, committed = await asyncio.gather(
            self._api_get(path_url=CONSTANTS.BALANCE_PATH_URL, is_auth_required=True,
                          limit_id=CONSTANTS.BALANCE_PATH_URL),
            self._api_get(path_url=CONSTANTS.POSITIONS_PATH_URL, is_auth_required=True,
                          limit_id=CONSTANTS.POSITIONS_PATH_URL),
            self._open_sell_commitments(),
        )
        available: Dict[str, Decimal] = {}
        total: Dict[str, Decimal] = {}
        for entry in (web_utils.response_data(balance_response) or {}).get("balances") or []:
            asset = str(entry["asset"]).upper()
            free = Decimal(str(entry.get("free") or 0))
            reserved = Decimal(str(entry.get("reserved") or 0))
            available[asset] = free
            total[asset] = free + reserved

        held: Dict[Tuple[str, str], Decimal] = {}
        for position in (web_utils.response_data(positions_response) or {}).get("positions") or []:
            key = (str(position.get("market_id")), str(position.get("side") or "").upper())
            if key[1] not in CONSTANTS.OUTCOMES:
                continue
            held[key] = held.get(key, s_decimal_0) + Decimal(str(position.get("lots") or 0))
        for (market_id, outcome), lots in held.items():
            if lots <= 0:
                continue
            asset = self.base_asset_for(market_id, outcome)
            total[asset] = lots
            available[asset] = max(lots - committed.get((market_id, outcome), s_decimal_0), s_decimal_0)

        for asset in set(self._account_balances.keys()) - set(total.keys()):
            self._account_balances.pop(asset, None)
            self._account_available_balances.pop(asset, None)
        self._account_balances.update(total)
        self._account_available_balances.update(available)

    # ----- user stream -----

    async def _user_stream_event_listener(self):
        """
        Account events say that orders or balances changed; the REST state is read right away.
        """
        async for event_message in self._iter_user_event_queue():
            try:
                if event_message.get("type") in CONSTANTS.WS_ACCOUNT_EVENTS:
                    self._open_order_rows = None
                    self._order_rows_by_id.clear()
                    self._poll_notifier.set()
            except asyncio.CancelledError:
                raise
            except Exception:
                self.logger().error("Unexpected error in user stream listener loop.", exc_info=True)
                await self._sleep(5.0)

    async def stop_network(self):
        if self._order_entry is not None:
            await self._order_entry.stop()
        await super().stop_network()

    # ----- factories -----

    def _create_web_assistants_factory(self) -> WebAssistantsFactory:
        return web_utils.build_api_factory(throttler=self._throttler, auth=self._auth)

    def _create_order_book_data_source(self) -> OrderBookTrackerDataSource:
        return PredictasiaxAPIOrderBookDataSource(
            trading_pairs=self._trading_pairs,
            connector=self,
            api_factory=self._web_assistants_factory,
            domain=self.domain,
        )

    def _create_user_stream_data_source(self) -> UserStreamTrackerDataSource:
        return PredictasiaxAPIUserStreamDataSource(
            auth=self._auth,
            connector=self,
            api_factory=self._web_assistants_factory,
            domain=self.domain,
        )

    async def _get_last_traded_price(self, trading_pair: str) -> float:
        prices = await self._orderbook_ds.get_last_traded_prices(trading_pairs=[trading_pair])
        return prices[trading_pair]

    def _time(self) -> float:
        return time.time()
