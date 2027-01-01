import asyncio
import copy
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from bidict import bidict

from hummingbot.connector.constants import s_decimal_NaN
from hummingbot.connector.derivative.backpack_perpetual import (
    backpack_perpetual_constants as CONSTANTS,
    backpack_perpetual_utils as utils,
    backpack_perpetual_web_utils as web_utils,
)
from hummingbot.connector.derivative.backpack_perpetual.backpack_perpetual_api_order_book_data_source import (
    BackpackPerpetualAPIOrderBookDataSource,
)
from hummingbot.connector.derivative.backpack_perpetual.backpack_perpetual_api_user_stream_data_source import (
    BackpackPerpetualAPIUserStreamDataSource,
)
from hummingbot.connector.derivative.backpack_perpetual.backpack_perpetual_auth import BackpackPerpetualAuth
from hummingbot.connector.derivative.position import Position
from hummingbot.connector.perpetual_derivative_py_base import PerpetualDerivativePyBase
from hummingbot.connector.trading_rule import TradingRule
from hummingbot.connector.utils import combine_to_hb_trading_pair, get_new_numeric_client_order_id
from hummingbot.core.data_type.common import OrderType, PositionAction, PositionMode, PositionSide, TradeType
from hummingbot.core.data_type.funding_info import FundingInfoUpdate
from hummingbot.core.data_type.in_flight_order import InFlightOrder, OrderState, OrderUpdate, TradeUpdate
from hummingbot.core.data_type.order_book_tracker_data_source import OrderBookTrackerDataSource
from hummingbot.core.data_type.trade_fee import AddedToCostTradeFee, TokenAmount, TradeFeeBase
from hummingbot.core.data_type.user_stream_tracker_data_source import UserStreamTrackerDataSource
from hummingbot.core.event.events import OrderFilledEvent
from hummingbot.core.utils.async_utils import safe_ensure_future
from hummingbot.core.utils.tracking_nonce import NonceCreator
from hummingbot.core.web_assistant.connections.data_types import RESTMethod
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory


class BackpackPerpetualDerivative(PerpetualDerivativePyBase):
    UPDATE_ORDER_STATUS_MIN_INTERVAL = 10.0
    web_utils = web_utils
    _VALID_EVENT_TYPES = {
        "orderAccepted",
        "orderCancelled",
        "orderExpired",
        "orderFill",
        "orderModified",
        "triggerPlaced",
        "triggerFailed",
        "positionOpened",
        "positionClosed",
        "positionAdjusted",
    }

    def __init__(self,
                 backpack_api_key: str,
                 backpack_api_secret: str,
                 balance_asset_limit: Optional[Dict[str, Dict[str, Decimal]]] = None,
                 rate_limits_share_pct: Decimal = Decimal("100"),
                 trading_pairs: Optional[List[str]] = None,
                 trading_required: bool = True,
                 domain: str = CONSTANTS.DEFAULT_DOMAIN,
                 ):
        self.api_key = backpack_api_key
        self.secret_key = backpack_api_secret
        self._domain = domain
        self._trading_required = trading_required
        self._trading_pairs = trading_pairs
        self._last_trades_poll_backpack_timestamp = 1.0
        self._nonce_creator = NonceCreator.for_milliseconds()
        self._leverage = None  # Will be fetched on first use
        self._leverage_initialized = False
        self._position_mode = None
        self._funding_interval_hours_by_pair: Dict[str, Optional[int]] = {}
        super().__init__(balance_asset_limit, rate_limits_share_pct)
        # Backpack exposes no balance websocket stream, so available balance is refreshed only by the
        # REST collateralQuery poll (~5s). real_time_balance_update = False lets the base class bridge
        # that gap by locally reserving in-flight orders (apply_balance_update_since_snapshot) until the
        # next poll. We override in_flight_asset_balances() below so the local reservation matches how a
        # cross-margin, USDC-settled perpetual actually locks collateral -- the base (spot) implementation
        # reserves each order's full quote notional (over-reserving longs -> root cause of #8168, false
        # "Not enough budget") or the base asset for sells (leaving shorts unreserved), neither correct here.
        self.real_time_balance_update = False

    def in_flight_asset_balances(self, in_flight_orders: Dict[str, InFlightOrder]) -> Dict[str, Decimal]:
        """
        Reserve each open order's *initial margin* (notional / leverage) against the USDC collateral,
        for both buys and sells. Backpack perpetual is cross-margin and USDC-settled, so an order locks
        only its margin -- not the full notional, and never the base asset. This bridges the ~5s window
        between collateralQuery polls without the over-/under-reservation of the spot base implementation.
        """
        asset_balances: Dict[str, Decimal] = {}
        if in_flight_orders is None:
            return asset_balances
        leverage = self._leverage if self._leverage and self._leverage > 0 else Decimal("1")
        for order in (o for o in in_flight_orders.values()
                      if not (o.is_done or o.is_failure or o.is_cancelled)):
            if order.price is None or not order.price.is_finite():
                continue
            outstanding_amount = order.amount - order.executed_amount_base
            margin = outstanding_amount * order.price / leverage
            asset_balances[order.quote_asset] = asset_balances.get(order.quote_asset, Decimal("0")) + margin
        return asset_balances

    def order_filled_balances(self, starting_timestamp: float = 0) -> Dict[str, Decimal]:
        """Cross-margin, USDC-settled perpetual version of filled-balance accounting.

        The base (spot) implementation returns *full notional* for each fill: a buy fill
        debits ``-price * amount`` from quote, a sell fill credits ``+price * amount``.
        On a spot exchange this is correct because the quote currency actually changes
        hands. On a USDC-settled perpetual, however, fills do **not** move the full
        notional in/out of collateral -- only the *initial margin* (notional / leverage)
        is locked or released:

        - **OPEN** fill: the order's margin becomes position margin. Collateral is still
          locked, so the net effect on available balance is ``-margin`` regardless of
          buy/sell direction. The base class would return ``-notional`` (buy) or
          ``+notional`` (sell), both wrong by a factor of ~leverage.
        - **CLOSE** fill: the position margin is released **and** the realised PnL is
          settled in USDC. The net effect on available balance is ``+margin`` (the
          margin of the closed portion is returned). The base class would return
          ``-notional`` (buy-to-close) or ``+notional`` (sell-to-close), again wrong.

        We therefore return *margin* (notional / leverage) with a sign determined by
        ``PositionAction``: negative for OPEN (collateral stays locked), positive for
        CLOSE (collateral is released). This keeps the unit consistent with
        ``in_flight_asset_balances()`` so that ``apply_balance_update_since_snapshot()``
        can combine them without a leverage correction.

        Non-USDC currencies fall through to the base implementation (Backpack perp only
        settles in USDC, so this branch is never hit in production but keeps the override
        safe for any future multi-collateral support).
        """
        order_filled_events = list(filter(lambda e: isinstance(e, OrderFilledEvent), self.event_logs))
        order_filled_events = [o for o in order_filled_events if o.timestamp > starting_timestamp]
        leverage = self._leverage if self._leverage and self._leverage > 0 else Decimal("1")
        balances: Dict[str, Decimal] = {}
        for event in order_filled_events:
            quote = event.trading_pair.split("-")[1]
            if quote != CONSTANTS.CURRENCY:
                # Delegate to spot logic for non-USDC quotes (future-proofing)
                return super().order_filled_balances(starting_timestamp)
            notional = event.price * event.amount
            margin = notional / leverage
            # OPEN locks margin (negative), CLOSE releases margin (positive)
            if event.position == PositionAction.OPEN.value:
                quote_value = -margin
            elif event.position == PositionAction.CLOSE.value:
                quote_value = margin
            else:
                # NIL (unknown) — fall back to spot sign to avoid hiding bugs
                quote_value = notional if event.trade_type is TradeType.SELL else -notional
            if quote not in balances:
                balances[quote] = Decimal("0")
            balances[quote] += quote_value
        return balances

    def apply_balance_update_since_snapshot(self, currency: str, available_balance: Decimal) -> Decimal:
        """Cross-margin, USDC-settled perpetual version of the snapshot reconciliation.

        The base (spot) implementation mixes two incompatible units:
          - ``in_flight_asset_balances()`` returns *margin* (notional / leverage) -- overridden above
          - ``order_filled_balances()`` returns *full notional* (not divided by leverage)

        That mismatch causes ~leverage-fold over-reservation after each fill, driving
        ``get_available_balance()`` negative and triggering false "Not enough budget" errors
        (root cause of the post-fill failure observed after PR #8323).

        Backpack's REST ``netEquityAvailable`` is the *free collateral* -- it already nets out the
        margin of open positions AND open orders (confirmed empirically: with 79.14$ total,
        25.78$ position margin and 14.92$ open-orders margin, REST returns 38.44$; with no open
        orders it returns total - position_margin). See ``MarginAccountSummary`` in Backpack docs:
        ``netExposureFutures`` is "Total exposure of positions as well potential open positions".

        Both ``in_flight_asset_balances()`` and ``order_filled_balances()`` are overridden to
        return *margin* (notional / leverage) in consistent units, so the reconciliation is a
        simple algebraic identity:

        - ``available_balance`` (REST) already subtracts ``snapshot_margin`` at time T0
        - ``in_flight_margin`` covers ALL current in-flight orders (snapshot + new ones)
        - adding ``snapshot_margin`` back cancels the part already netted out by REST, leaving
          only the margin of orders created since T0 to subtract
        - ``fills_margin`` corrects for fills since T0: OPEN fills keep collateral locked
          (negative), CLOSE fills release it (positive). This matches what REST will report
          at the next poll, so the local view stays accurate between polls.
        """
        if currency != CONSTANTS.CURRENCY:
            return super().apply_balance_update_since_snapshot(currency, available_balance)
        snapshot_margin = self.in_flight_asset_balances(self._in_flight_orders_snapshot).get(currency, Decimal("0"))
        in_flight_margin = self.in_flight_asset_balances(self.in_flight_orders).get(currency, Decimal("0"))
        fills_margin = self.order_filled_balances(self._in_flight_orders_snapshot_timestamp).get(currency, Decimal("0"))
        return available_balance + snapshot_margin - in_flight_margin + fills_margin

    @staticmethod
    def backpack_order_type(order_type: OrderType) -> str:
        return "Limit" if order_type in [OrderType.LIMIT, OrderType.LIMIT_MAKER] else "Market"

    @staticmethod
    def to_hb_order_type(backpack_type: str) -> OrderType:
        return OrderType[backpack_type]

    @property
    def authenticator(self):
        return BackpackPerpetualAuth(
            api_key=self.api_key,
            secret_key=self.secret_key,
            time_provider=self._time_synchronizer)

    @property
    def name(self) -> str:
        if self._domain == "exchange":
            return "backpack_perpetual"
        else:
            return f"backpack_perpetual_{self._domain}"

    @property
    def rate_limits_rules(self):
        return CONSTANTS.RATE_LIMITS

    @property
    def domain(self):
        return self._domain

    @property
    def client_order_id_max_length(self):
        return CONSTANTS.MAX_ORDER_ID_LEN

    @property
    def client_order_id_prefix(self):
        return CONSTANTS.HBOT_ORDER_ID_PREFIX

    @property
    def trading_rules_request_path(self):
        return CONSTANTS.EXCHANGE_INFO_PATH_URL

    @property
    def trading_pairs_request_path(self):
        return CONSTANTS.EXCHANGE_INFO_PATH_URL

    @property
    def check_network_request_path(self):
        return CONSTANTS.PING_PATH_URL

    @property
    def trading_pairs(self):
        return self._trading_pairs

    @property
    def is_cancel_request_in_exchange_synchronous(self) -> bool:
        return True

    @property
    def is_trading_required(self) -> bool:
        return self._trading_required

    def supported_order_types(self):
        return [OrderType.LIMIT, OrderType.LIMIT_MAKER, OrderType.MARKET]

    def buy(self, trading_pair: str, amount: Decimal, order_type=OrderType.LIMIT, price: Decimal = s_decimal_NaN, **kwargs) -> str:
        """
        Override to use simple uint32 order IDs for Backpack
        """
        new_order_id = get_new_numeric_client_order_id(nonce_creator=self._nonce_creator,
                                                       max_id_bit_count=CONSTANTS.MAX_ORDER_ID_LEN)
        numeric_order_id = str(new_order_id)

        safe_ensure_future(
            self._create_order(
                trade_type=TradeType.BUY,
                order_id=numeric_order_id,
                trading_pair=trading_pair,
                amount=amount,
                order_type=order_type,
                price=price,
                **kwargs,
            )
        )
        return numeric_order_id

    def sell(self, trading_pair: str, amount: Decimal, order_type: OrderType = OrderType.LIMIT, price: Decimal = s_decimal_NaN, **kwargs) -> str:
        """
        Override to use simple uint32 order IDs for Backpack
        """
        new_order_id = get_new_numeric_client_order_id(nonce_creator=self._nonce_creator,
                                                       max_id_bit_count=CONSTANTS.MAX_ORDER_ID_LEN)
        numeric_order_id = str(new_order_id)
        safe_ensure_future(
            self._create_order(
                trade_type=TradeType.SELL,
                order_id=numeric_order_id,
                trading_pair=trading_pair,
                amount=amount,
                order_type=order_type,
                price=price,
                **kwargs,
            )
        )
        return numeric_order_id

    def _is_request_exception_related_to_time_synchronizer(self, request_exception: Exception):
        request_description = str(request_exception)

        is_time_synchronizer_related = (
            "INVALID_CLIENT_REQUEST" in request_description
            and (
                "timestamp" in request_description.lower()
                or "Invalid timestamp" in request_description
                or "Request has expired" in request_description
            )
        )
        return is_time_synchronizer_related

    def _is_order_not_found_during_status_update_error(self, status_update_exception: Exception) -> bool:
        return str(CONSTANTS.ORDER_NOT_EXIST_ERROR_CODE) in str(
            status_update_exception
        ) and CONSTANTS.ORDER_NOT_EXIST_MESSAGE in str(status_update_exception)

    def _is_order_not_found_during_cancelation_error(self, cancelation_exception: Exception) -> bool:
        return str(CONSTANTS.UNKNOWN_ORDER_ERROR_CODE) in str(
            cancelation_exception
        ) and CONSTANTS.UNKNOWN_ORDER_MESSAGE in str(cancelation_exception)

    def _is_post_only_rejection_error(self, order_type: OrderType, exception: Exception) -> bool:
        return order_type is OrderType.LIMIT_MAKER and "would immediately match and take liquidity" in str(exception)

    def _create_web_assistants_factory(self) -> WebAssistantsFactory:
        return web_utils.build_api_factory(
            throttler=self._throttler,
            time_synchronizer=self._time_synchronizer,
            domain=self._domain,
            auth=self._auth)

    def _create_order_book_data_source(self) -> OrderBookTrackerDataSource:
        return BackpackPerpetualAPIOrderBookDataSource(
            trading_pairs=self._trading_pairs,
            connector=self,
            domain=self.domain,
            api_factory=self._web_assistants_factory)

    def _create_user_stream_data_source(self) -> UserStreamTrackerDataSource:
        return BackpackPerpetualAPIUserStreamDataSource(
            auth=self._auth,
            trading_pairs=self._trading_pairs,
            connector=self,
            api_factory=self._web_assistants_factory,
            domain=self.domain,
        )

    def _get_fee(self,
                 base_currency: str,
                 quote_currency: str,
                 order_type: OrderType,
                 order_side: TradeType,
                 amount: Decimal,
                 position_action: PositionAction = PositionAction.NIL,
                 price: Decimal = s_decimal_NaN,
                 is_maker: Optional[bool] = None) -> TradeFeeBase:
        is_maker = order_type in [OrderType.LIMIT, OrderType.LIMIT_MAKER]
        return AddedToCostTradeFee(percent=self.estimate_fee_pct(is_maker))

    def exchange_symbol_associated_to_pair(self, trading_pair: str) -> str:
        return trading_pair.replace("-", "_") + "_PERP"

    def trading_pair_associated_to_exchange_symbol(self, symbol: str) -> str:
        return symbol.replace("_", "-").replace("-PERP", "")

    async def _place_order(self,
                           order_id: str,
                           trading_pair: str,
                           amount: Decimal,
                           trade_type: TradeType,
                           order_type: OrderType,
                           price: Decimal,
                           position_action: PositionAction = PositionAction.NIL,
                           **kwargs) -> Tuple[str, float]:
        amount_str = f"{amount:f}"
        order_type_enum = self.backpack_order_type(order_type)
        side_str = CONSTANTS.SIDE_BUY if trade_type is TradeType.BUY else CONSTANTS.SIDE_SELL
        symbol = self.exchange_symbol_associated_to_pair(trading_pair=trading_pair)
        data = {
            "instruction": "orderExecute",
            "symbol": symbol,
            "side": side_str,
            "quantity": amount_str,
            "clientId": int(order_id),
            "orderType": order_type_enum,
        }
        if order_type_enum == "Limit":
            price_str = f"{price:f}"
            data["price"] = price_str
            data["postOnly"] = order_type == OrderType.LIMIT_MAKER
            data["timeInForce"] = CONSTANTS.TIME_IN_FORCE_GTC
        try:
            order_result = await self._api_post(
                path_url=CONSTANTS.ORDER_PATH_URL,
                data=data,
                is_auth_required=True)
            o_id = str(order_result["id"])
            transact_time = order_result["createdAt"] * 1e-3
        except IOError as e:
            error_description = str(e)

            is_post_only_rejection = (
                order_type == OrderType.LIMIT_MAKER
                and "INVALID_ORDER" in error_description
                and "Order would immediately match and take" in error_description
            )

            if is_post_only_rejection:
                side = "BUY" if trade_type is TradeType.BUY else "SELL"
                raise ValueError(
                    f"LIMIT_MAKER order would immediately match and take liquidity. "
                    f"Price {price} crosses the spread for {side} order on {trading_pair}. "
                    f"Backpack error: {error_description}"
                ) from e

            # Check for server overload
            is_server_overloaded = (
                "503" in error_description
                and "Unknown error, please check your request or try again later." in error_description
            )
            if is_server_overloaded:
                o_id = "UNKNOWN"
                transact_time = self._time_synchronizer.time()
            else:
                raise
        return o_id, transact_time

    async def _place_cancel(self, order_id: str, tracked_order: InFlightOrder):
        symbol = self.exchange_symbol_associated_to_pair(trading_pair=tracked_order.trading_pair)
        api_params = {
            "instruction": "orderCancel",
            "symbol": symbol,
            "clientId": int(order_id),
        }
        cancel_result = await self._api_delete(
            path_url=CONSTANTS.ORDER_PATH_URL,
            data=api_params,
            is_auth_required=True)
        if cancel_result.get("status") == "Cancelled":
            return True
        return False

    async def _format_trading_rules(self, exchange_info_dict: List[Dict[str, Any]]) -> List[TradingRule]:
        """
        Signature type modified from dict to list due to the new exchange info format.
        """
        trading_pair_rules = exchange_info_dict.copy()
        retval = []
        for rule in trading_pair_rules:
            if not utils.is_exchange_information_valid(rule):
                continue
            try:
                trading_pair = self.trading_pair_associated_to_exchange_symbol(symbol=rule.get("symbol"))
                filters = rule.get("filters")

                min_order_size = Decimal(filters["quantity"]["minQuantity"])
                tick_size = Decimal(filters["price"]["tickSize"])
                step_size = Decimal(filters["quantity"]["stepSize"])
                min_notional = Decimal("0")  # same as Bybit inverse, disables notional validation
                retval.append(
                    TradingRule(trading_pair,
                                min_order_size=min_order_size,
                                min_price_increment=Decimal(tick_size),
                                min_base_amount_increment=Decimal(step_size),
                                min_notional_size=Decimal(min_notional)))
                self._refresh_funding_interval(trading_pair=trading_pair, market=rule)
            except Exception:
                self.logger().exception(f"Error parsing the trading pair rule {rule}. Skipping.")
        return retval

    async def funding_interval_hours(self, trading_pair: str) -> Optional[int]:
        # The trading-rules poll stores the interval of every perpetual market. It is run here only if it has not
        # stored one for the pair yet, so the markets list is not requested when the data is already there.
        if trading_pair not in self._funding_interval_hours_by_pair:
            await self._update_trading_rules()
        return self._funding_interval_hours_by_pair.get(trading_pair)

    def _refresh_funding_interval(self, trading_pair: str, market: Dict[str, Any]) -> None:
        # "fundingInterval" is per market, in milliseconds, and null for some markets. It can change while the
        # connector runs and the markPrice stream does not carry it, so it is kept current from the markets list
        # that is polled with the trading rules. Only PERP rows get here: the SPOT row of the same pair carries a
        # fundingInterval of its own.
        funding_interval_ms = market.get("fundingInterval")
        funding_interval_hours = (
            int(Decimal(str(funding_interval_ms)) / Decimal(60 * 60 * 1000)) if funding_interval_ms else None
        )
        self._funding_interval_hours_by_pair[trading_pair] = funding_interval_hours
        if funding_interval_hours and trading_pair in (self._trading_pairs or []):
            self._perpetual_trading.funding_info_stream.put_nowait(
                FundingInfoUpdate(trading_pair=trading_pair, funding_interval_hours=funding_interval_hours)
            )

    async def _update_trading_fees(self):
        pass

    async def _user_stream_event_listener(self):
        async for event_message in self._iter_user_event_queue():
            try:
                if not self._validate_event_message(event_message):
                    continue
                stream = event_message["stream"]
                if "positionUpdate" in stream:
                    await self._parse_and_process_position_message(event_message)
                elif "orderUpdate" in stream:
                    self._parse_and_process_order_message(event_message)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.logger().error("Unexpected error in user stream listener loop.", exc_info=True)
                await self._sleep(5.0)

    def _validate_event_message(self, event_message) -> bool:
        stream = event_message.get("stream")
        data = event_message.get("data")
        return bool(stream and data)

    async def _parse_and_process_position_message(self, event_message: Dict[str, Any]):
        data = event_message.get("data")
        hb_trading_pair = self.trading_pair_associated_to_exchange_symbol(data.get("s"))
        quantity = Decimal(data.get("q", "0"))
        side = PositionSide.LONG if quantity > 0 else PositionSide.SHORT
        position = self._perpetual_trading.get_position(hb_trading_pair, side)
        if position is not None:
            amount = abs(quantity)
            if amount == Decimal("0"):
                pos_key = self._perpetual_trading.position_key(hb_trading_pair, side)
                self._perpetual_trading.remove_position(pos_key)
            else:
                position.update_position(position_side=side,
                                         unrealized_pnl=Decimal(data["P"]),
                                         entry_price=Decimal(data["B"]),
                                         amount=amount)
        else:
            await self._update_positions()

    def _parse_and_process_order_message(self, event_message: Dict[str, Any]):
        data = event_message.get("data")
        event_type = data.get("e")
        exchange_order_id = str(data.get("i"))
        client_order_id = str(data.get("c"))

        if event_type not in self._VALID_EVENT_TYPES:
            return

        # 1) Resolve tracked order
        tracked_order = None

        if client_order_id is not None:
            tracked_order = self._order_tracker.all_updatable_orders.get(client_order_id)

        # Fallback: sometimes 'c' is absent; match by exchange_order_id
        if tracked_order is None and exchange_order_id is not None:
            for o in self._order_tracker.all_updatable_orders.values():
                if str(o.exchange_order_id) == exchange_order_id:
                    tracked_order = o
                    client_order_id = o.client_order_id  # recover internal id
                    break

        # If still not found, nothing to update
        if tracked_order is None or client_order_id is None:
            return

        # 2) Trade fill event
        if event_type == "orderFill":
            # Trade fields are only present on orderFill events
            fee_token = data.get("N")
            fee_amount = data.get("n")

            fee = TradeFeeBase.new_perpetual_fee(
                fee_schema=self.trade_fee_schema(),
                position_action=PositionAction.NIL,
                percent_token=fee_token,
                flat_fees=(
                    [TokenAmount(amount=Decimal(str(fee_amount)), token=str(fee_token))]
                    if fee_token is not None and fee_amount is not None
                    else []
                ),
            )

            fill_qty = Decimal(str(data["l"]))
            fill_price = Decimal(str(data["L"]))

            trade_update = TradeUpdate(
                trade_id=str(data["t"]),
                client_order_id=client_order_id,
                exchange_order_id=exchange_order_id,
                trading_pair=tracked_order.trading_pair,
                fee=fee,
                fill_base_amount=fill_qty,
                fill_quote_amount=fill_qty * fill_price,
                fill_price=fill_price,
                # Backpack timestamps are microseconds
                fill_timestamp=data["T"] * 1e-6,
            )
            self._order_tracker.process_trade_update(trade_update)

        # 3) Order state update
        raw_state = data.get("X")
        new_state = CONSTANTS.ORDER_STATE.get(raw_state, OrderState.FAILED)

        order_update = OrderUpdate(
            trading_pair=tracked_order.trading_pair,
            # Backpack event time is microseconds
            update_timestamp=data["E"] * 1e-6,
            new_state=new_state,
            client_order_id=client_order_id,
            exchange_order_id=exchange_order_id,
        )
        self._order_tracker.process_order_update(order_update=order_update)

    async def _all_trade_updates_for_order(self, order: InFlightOrder) -> List[TradeUpdate]:
        trade_updates = []

        if order.exchange_order_id is not None:
            exchange_order_id = order.exchange_order_id
            trading_pair = self.exchange_symbol_associated_to_pair(trading_pair=order.trading_pair)
            try:
                params = {
                    "instruction": "fillHistoryQueryAll",
                    "symbol": trading_pair,
                    "orderId": exchange_order_id
                }
                all_fills_response = await self._api_get(
                    path_url=CONSTANTS.MY_TRADES_PATH_URL,
                    params=params,
                    is_auth_required=True)

                # Check for error responses from the exchange
                if isinstance(all_fills_response, dict) and "code" in all_fills_response:
                    code = all_fills_response["code"]
                    if code == "INVALID_ORDER":
                        # Order doesn't exist on exchange, mark as failed
                        order_update = OrderUpdate(
                            trading_pair=order.trading_pair,
                            new_state=OrderState.FAILED,
                            client_order_id=order.client_order_id,
                            exchange_order_id=order.exchange_order_id,
                            update_timestamp=self._time_synchronizer.time(),
                            misc_updates={
                                "error_type": "INVALID_ORDER",
                                "error_message": all_fills_response.get("msg", "Order does not exist on exchange")
                            }
                        )
                        self._order_tracker.process_order_update(order_update=order_update)
                        return trade_updates

                # Process trade fills
                for trade in all_fills_response:
                    exchange_order_id = str(trade["orderId"])
                    fee = TradeFeeBase.new_perpetual_fee(
                        fee_schema=self.trade_fee_schema(),
                        position_action=PositionAction.NIL,
                        percent_token=trade["feeSymbol"],
                        flat_fees=[TokenAmount(amount=Decimal(trade["fee"]), token=trade["feeSymbol"])]
                    )
                    trade_update = TradeUpdate(
                        trade_id=str(trade["tradeId"]),
                        client_order_id=order.client_order_id,
                        exchange_order_id=exchange_order_id,
                        trading_pair=trading_pair,
                        fee=fee,
                        fill_base_amount=Decimal(trade["quantity"]),
                        fill_quote_amount=Decimal(trade["quantity"]) * Decimal(trade["price"]),
                        fill_price=Decimal(trade["price"]),
                        fill_timestamp=pd.Timestamp(trade["timestamp"]).timestamp(),
                    )
                    trade_updates.append(trade_update)
            except IOError as ex:
                if not self._is_request_exception_related_to_time_synchronizer(request_exception=ex):
                    raise
        return trade_updates

    async def _request_order_status(self, tracked_order: InFlightOrder) -> OrderUpdate:
        trading_pair = self.exchange_symbol_associated_to_pair(trading_pair=tracked_order.trading_pair)
        updated_order_data = await self._api_get(
            path_url=CONSTANTS.ORDER_PATH_URL,
            params={
                "instruction": "orderQuery",
                "symbol": trading_pair,
                "clientId": tracked_order.client_order_id},
            is_auth_required=True)

        new_state = CONSTANTS.ORDER_STATE[updated_order_data["status"]]

        order_update = OrderUpdate(
            client_order_id=tracked_order.client_order_id,
            exchange_order_id=str(updated_order_data["id"]),
            trading_pair=tracked_order.trading_pair,
            update_timestamp=updated_order_data["createdAt"] * 1e-3,
            new_state=new_state,
        )

        return order_update

    async def _update_balances(self):
        """
        Calls the REST API to update total and available balances.
        For perpetual futures with cross-margin, we report the netEquity and netEquityAvailable
        as the total and available balances in the quote currency (USDC).
        """
        account_info = await self._api_get(
            path_url=CONSTANTS.BALANCE_PATH_URL,
            params={"instruction": "collateralQuery"},
            is_auth_required=True)

        quote = CONSTANTS.CURRENCY
        self._account_balances[quote] = Decimal(account_info["netEquity"])
        self._account_available_balances[quote] = Decimal(account_info["netEquityAvailable"])
        # Refresh the in-flight orders snapshot so that apply_balance_update_since_snapshot()
        # and order_filled_balances(snapshot_timestamp) only consider orders/fills since the
        # last REST poll. Without this, the snapshot timestamp stays at 0.0 for the bot's
        # lifetime (perpetual_derivative_py_base bypasses _update_all_balances which normally
        # refreshes it), causing cumulative double-counting of fills and a negative available
        # balance -- root cause of the persistent "Not enough budget" after the first fill.
        if not self.real_time_balance_update:
            self._in_flight_orders_snapshot = {k: copy.copy(v) for k, v in self.in_flight_orders.items()}
            self._in_flight_orders_snapshot_timestamp = self.current_timestamp

    def _initialize_trading_pair_symbols_from_exchange_info(self, exchange_info: List[Dict[str, Any]]):
        mapping = bidict()
        for symbol_data in exchange_info:
            if utils.is_exchange_information_valid(symbol_data):
                mapping[symbol_data["symbol"]] = combine_to_hb_trading_pair(base=symbol_data["baseSymbol"],
                                                                            quote=symbol_data["quoteSymbol"])
        self._set_trading_pair_symbol_map(mapping)

    async def _get_last_traded_price(self, trading_pair: str) -> float:
        params = {
            "symbol": self.exchange_symbol_associated_to_pair(trading_pair=trading_pair)
        }

        resp_json = await self._api_request(
            method=RESTMethod.GET,
            path_url=CONSTANTS.TICKER_PRICE_CHANGE_PATH_URL,
            params=params
        )

        return float(resp_json["lastPrice"])

    @property
    def funding_fee_poll_interval(self) -> int:
        return 120

    def supported_position_modes(self) -> List:
        return [PositionMode.ONEWAY]

    def get_buy_collateral_token(self, trading_pair: str) -> str:
        trading_rule: TradingRule = self._trading_rules.get(trading_pair)
        return trading_rule.buy_order_collateral_token

    def get_sell_collateral_token(self, trading_pair: str) -> str:
        trading_rule: TradingRule = self._trading_rules.get(trading_pair)
        return trading_rule.sell_order_collateral_token

    async def _initialize_leverage_if_needed(self):
        """Fetch and initialize leverage from exchange if not already set."""
        if not self._leverage_initialized:
            try:
                account_info = await self._api_get(
                    path_url=CONSTANTS.ACCOUNT_PATH_URL,
                    params={"instruction": "accountQuery"},
                    is_auth_required=True
                )
                self._leverage = Decimal(str(account_info.get("leverageLimit", "1")))
                self._leverage_initialized = True
            except Exception as e:
                self.logger().warning(f"Failed to fetch leverage. Positions will be loaded on next polling loop: {e}")
                raise

    async def _update_positions(self):
        try:
            await self._initialize_leverage_if_needed()
        except Exception:
            return

        params = {
            "instruction": "positionQuery",
        }
        try:
            positions = await self._api_get(path_url=CONSTANTS.POSITIONS_PATH_URL,
                                            params=params,
                                            is_auth_required=True)
            for position in positions:
                trading_pair = position.get("symbol")
                try:
                    hb_trading_pair = self.trading_pair_associated_to_exchange_symbol(trading_pair)
                except KeyError:
                    # Ignore results for which their symbols is not tracked by the connector
                    continue
                unrealized_pnl = Decimal(position.get("pnlUnrealized"))
                entry_price = Decimal(position.get("entryPrice"))
                net_quantity = Decimal(position.get("netQuantity", "0"))
                amount = abs(net_quantity)
                position_side = PositionSide.SHORT if net_quantity < 0 else PositionSide.LONG
                pos_key = self._perpetual_trading.position_key(hb_trading_pair, position_side)
                if amount != 0:
                    _position = Position(
                        trading_pair=self.trading_pair_associated_to_exchange_symbol(trading_pair),
                        position_side=position_side,
                        unrealized_pnl=unrealized_pnl,
                        entry_price=entry_price,
                        amount=amount,
                        leverage=self._leverage
                    )
                    self._perpetual_trading.set_position(pos_key, _position)
                else:
                    self._perpetual_trading.remove_position(pos_key)
        except Exception as e:
            self.logger().error(f"Error fetching positions: {e}", exc_info=True)

    async def _trading_pair_position_mode_set(self, mode: PositionMode, trading_pair: str) -> Tuple[bool, str]:
        """
        Backpack only supports the ONEWAY position mode. This method validates the requested mode and reports
        success/failure back to the base ``_execute_set_position_mode`` flow, which is responsible for updating
        the local perpetual trading state and firing the corresponding account events.

        :return: A tuple of boolean (true if success) and error message if the exchange returns one on failure.
        """
        if mode != PositionMode.ONEWAY:
            self.logger().debug(
                f"Backpack encountered a problem switching position mode to "
                f"{mode} for {trading_pair}"
                f" (Backpack only supports the ONEWAY position mode)"
            )
            return False, "Backpack only supports the ONEWAY position mode."

        self._position_mode = PositionMode.ONEWAY
        self.logger().debug(f"Backpack switching position mode to " f"{mode} for {trading_pair} succeeded.")
        return True, ""

    async def _set_trading_pair_leverage(self, trading_pair: str, leverage: int) -> Tuple[bool, str]:
        if not leverage:
            return False, f"There is no leverage available for {trading_pair}."

        data = {
            "instruction": "accountUpdate",
            "leverageLimit": str(leverage),
        }
        try:
            # Backpack returns 200 with no content
            rest_assistant = await self._web_assistants_factory.get_rest_assistant()
            url = web_utils.private_rest_url(path_url=CONSTANTS.ACCOUNT_PATH_URL, domain=self._domain)

            response = await rest_assistant.execute_request_and_get_response(
                url=url,
                data=data,
                method=RESTMethod.PATCH,
                is_auth_required=True,
                throttler_limit_id=CONSTANTS.ACCOUNT_PATH_URL,
            )

            # Check if status is 2xx (success)
            if 200 <= response.status < 300:
                self.logger().info(f"Successfully set leverage to {leverage} for account")
                self._leverage = Decimal(str(leverage))
                self._leverage_initialized = True
                return True, ""
            else:
                error_text = await response.text()
                error_msg = f"Failed to set leverage: HTTP {response.status} - {error_text}"
                self.logger().error(error_msg)
                return False, error_msg
        except Exception as e:
            error_msg = f"Error setting leverage for {trading_pair}: {str(e)}"
            self.logger().error(error_msg, exc_info=True)
            return False, error_msg

    async def _fetch_last_fee_payment(self, trading_pair: str) -> Tuple[float, Decimal, Decimal]:
        params = {
            "instruction": "fundingHistoryQueryAll",
            "symbol": self.exchange_symbol_associated_to_pair(trading_pair=trading_pair),
            "sortDirection": "Desc",
        }
        funding_payment_info = await self._api_get(path_url=CONSTANTS.FUNDING_PAYMENTS_PATH_URL,
                                                   params=params,
                                                   is_auth_required=True)
        if not funding_payment_info:
            return 0, Decimal("-1"), Decimal("-1")
        last_payment = funding_payment_info[0]
        if last_payment:
            timestamp = pd.Timestamp(last_payment["intervalEndTimestamp"]).timestamp()
            rate = Decimal(last_payment["fundingRate"])
            amount = Decimal(last_payment["quantity"])
            return timestamp, rate, amount
        return 0, Decimal("-1"), Decimal("-1")
