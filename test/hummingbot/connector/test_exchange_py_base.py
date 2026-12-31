import asyncio
import unittest
from decimal import Decimal
from typing import Any, Awaitable, Dict, List, Optional, Tuple
from unittest.mock import MagicMock

import aiohttp

from hummingbot.connector.exchange_py_base import ExchangePyBase
from hummingbot.connector.trading_rule import TradingRule
from hummingbot.core.data_type.common import OrderType, TradeType
from hummingbot.core.data_type.in_flight_order import InFlightOrder, OrderState, OrderUpdate, TradeUpdate
from hummingbot.core.data_type.trade_fee import AddedToCostTradeFee
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory


class _NotFoundError(Exception):
    pass


class _TimeSyncError(Exception):
    pass


class MockExchangePyBase(ExchangePyBase):
    """
    The smallest concrete ExchangePyBase: every abstract hook is a trivial stub, so base-class
    error-classification logic (not a real connector's behavior) is what's under test.
    """

    place_cancel_exception: Optional[Exception] = None
    place_order_exception: Optional[Exception] = None
    order_status_update: Optional[OrderUpdate] = None
    trade_updates: Optional[List[TradeUpdate]] = None
    recovers_unknown_order_creation: bool = True

    @property
    def _can_recover_unknown_order_creation(self) -> bool:
        return self.recovers_unknown_order_creation

    @property
    def name(self) -> str:
        return "mock_exchange"

    @property
    def authenticator(self):
        return None

    @property
    def rate_limits_rules(self) -> List:
        return []

    @property
    def domain(self) -> str:
        return "mock"

    @property
    def client_order_id_max_length(self) -> int:
        return 32

    @property
    def client_order_id_prefix(self) -> str:
        return ""

    @property
    def trading_rules_request_path(self) -> str:
        return ""

    @property
    def trading_pairs_request_path(self) -> str:
        return ""

    @property
    def check_network_request_path(self) -> str:
        return ""

    @property
    def trading_pairs(self) -> List[str]:
        return ["COINALPHA-HBOT"]

    @property
    def is_cancel_request_in_exchange_synchronous(self) -> bool:
        return True

    @property
    def is_trading_required(self) -> bool:
        return False

    def supported_order_types(self) -> List[OrderType]:
        return [OrderType.LIMIT]

    def _is_request_exception_related_to_time_synchronizer(self, request_exception: Exception) -> bool:
        return isinstance(request_exception, _TimeSyncError)

    def _is_order_not_found_during_status_update_error(self, status_update_exception: Exception) -> bool:
        return isinstance(status_update_exception, _NotFoundError)

    def _is_order_not_found_during_cancelation_error(self, cancelation_exception: Exception) -> bool:
        return isinstance(cancelation_exception, _NotFoundError)

    async def _place_cancel(self, order_id: str, tracked_order: InFlightOrder):
        if self.place_cancel_exception is not None:
            raise self.place_cancel_exception
        return True

    async def _place_order(
        self, order_id: str, trading_pair: str, amount: Decimal, trade_type: TradeType,
        order_type: OrderType, price: Decimal, **kwargs,
    ) -> Tuple[str, float]:
        if self.place_order_exception is not None:
            raise self.place_order_exception
        return "someExchangeOrderId", self.current_timestamp

    def _get_fee(
        self, base_currency: str, quote_currency: str, order_type: OrderType, order_side: TradeType,
        amount: Decimal, price: Decimal = Decimal("NaN"), is_maker: Optional[bool] = None,
    ) -> AddedToCostTradeFee:
        raise NotImplementedError

    async def _update_trading_fees(self):
        raise NotImplementedError

    async def _user_stream_event_listener(self):
        raise NotImplementedError

    async def _format_trading_rules(self, exchange_info_dict: Dict[str, Any]) -> List:
        raise NotImplementedError

    async def _update_balances(self):
        raise NotImplementedError

    async def _all_trade_updates_for_order(self, order: InFlightOrder) -> List[TradeUpdate]:
        if order.exchange_order_id is None:
            return []
        return list(self.trade_updates or [])

    async def _request_order_status(self, tracked_order: InFlightOrder):
        if self.order_status_update is None:
            raise NotImplementedError
        return self.order_status_update

    def _create_web_assistants_factory(self) -> WebAssistantsFactory:
        return MagicMock()

    def _create_order_book_data_source(self):
        return MagicMock()

    def _create_user_stream_data_source(self):
        return MagicMock()

    def _initialize_trading_pair_symbols_from_exchange_info(self, exchange_info: Dict[str, Any]):
        pass


class ExchangePyBaseTransientErrorTest(unittest.TestCase):
    level = 0

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.ev_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(cls.ev_loop)

    def setUp(self) -> None:
        super().setUp()
        self.log_records = []
        self.exchange = MockExchangePyBase()
        self.exchange._set_current_timestamp(1640000000.0)
        self.exchange.logger().setLevel(1)
        self.exchange.logger().addHandler(self)

    def handle(self, record):
        self.log_records.append(record)

    def async_run_with_timeout(self, coroutine: Awaitable, timeout: float = 1):
        return self.ev_loop.run_until_complete(asyncio.wait_for(coroutine, timeout))

    def _track_order(self, exchange_order_id: Optional[str] = "someExchangeOrderId") -> InFlightOrder:
        order = InFlightOrder(
            client_order_id="someClientOrderId",
            exchange_order_id=exchange_order_id,
            trading_pair="COINALPHA-HBOT",
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            amount=Decimal("1000.0"),
            creation_timestamp=1640001112.0,
            price=Decimal("1.0"),
            initial_state=OrderState.OPEN,
        )
        self.exchange._order_tracker.start_tracking_order(order)
        return order

    def _not_found_count(self, order: InFlightOrder) -> int:
        return self.exchange._order_tracker._order_not_found_records.get(order.client_order_id, 0)

    # === _is_transient_request_error / _is_status_update_error_counted_as_not_found ===

    def test_classified_not_found_counts_even_when_transient(self):
        order = self._track_order()
        error = _NotFoundError("exchange says this order does not exist")
        self.assertTrue(self.exchange._is_status_update_error_counted_as_not_found(order=order, error=error))

    def test_missing_exchange_order_id_counts_even_on_timeout(self):
        order = self._track_order(exchange_order_id=None)
        self.assertTrue(
            self.exchange._is_status_update_error_counted_as_not_found(order=order, error=asyncio.TimeoutError())
        )

    def test_connection_error_does_not_count(self):
        order = self._track_order()
        error = aiohttp.ClientConnectorError(connection_key=MagicMock(), os_error=OSError())
        self.assertFalse(self.exchange._is_status_update_error_counted_as_not_found(order=order, error=error))

    def test_timeout_with_exchange_id_does_not_count(self):
        order = self._track_order()
        self.assertFalse(
            self.exchange._is_status_update_error_counted_as_not_found(order=order, error=asyncio.TimeoutError())
        )

    def test_http_5xx_does_not_count(self):
        order = self._track_order()
        error = IOError("Error executing request GET ... HTTP status is 502. Error: Bad Gateway")
        self.assertFalse(self.exchange._is_status_update_error_counted_as_not_found(order=order, error=error))

    def test_http_429_does_not_count(self):
        order = self._track_order()
        error = IOError("Error executing request GET ... HTTP status is 429. Error: Too Many Requests")
        self.assertFalse(self.exchange._is_status_update_error_counted_as_not_found(order=order, error=error))

    def test_http_418_binance_ip_ban_does_not_count(self):
        order = self._track_order()
        error = IOError("Error executing request GET ... HTTP status is 418. Error: I'm a teapot")
        self.assertFalse(self.exchange._is_status_update_error_counted_as_not_found(order=order, error=error))

    def test_time_sync_error_does_not_count(self):
        order = self._track_order()
        self.assertFalse(
            self.exchange._is_status_update_error_counted_as_not_found(order=order, error=_TimeSyncError())
        )

    def test_http_401_counts(self):
        order = self._track_order()
        error = IOError("Error executing request GET ... HTTP status is 401. Error: Unauthorized")
        self.assertTrue(self.exchange._is_status_update_error_counted_as_not_found(order=order, error=error))

    def test_http_404_counts(self):
        order = self._track_order()
        error = IOError("Error executing request GET ... HTTP status is 404. Error: Not Found")
        self.assertTrue(self.exchange._is_status_update_error_counted_as_not_found(order=order, error=error))

    def test_plain_unclassified_error_counts(self):
        order = self._track_order()
        self.assertTrue(
            self.exchange._is_status_update_error_counted_as_not_found(order=order, error=ValueError("boom"))
        )

    # === _handle_update_error_for_active_order ===

    def test_handle_update_error_for_active_order_transient_does_not_count(self):
        order = self._track_order()
        self.async_run_with_timeout(
            self.exchange._handle_update_error_for_active_order(order=order, error=asyncio.TimeoutError())
        )
        self.assertEqual(0, self._not_found_count(order))
        self.assertIn(order.client_order_id, self.exchange.in_flight_orders)

    def test_handle_update_error_for_active_order_unclassified_counts(self):
        order = self._track_order()
        self.async_run_with_timeout(
            self.exchange._handle_update_error_for_active_order(order=order, error=ValueError("boom"))
        )
        self.assertEqual(1, self._not_found_count(order))

    def test_handle_update_error_for_active_order_no_exchange_id_counts_on_timeout(self):
        order = self._track_order(exchange_order_id=None)
        self.async_run_with_timeout(
            self.exchange._handle_update_error_for_active_order(order=order, error=asyncio.TimeoutError())
        )
        self.assertEqual(1, self._not_found_count(order))

    # === _execute_order_cancel ===

    def test_execute_order_cancel_timeout_with_exchange_id_does_not_count(self):
        order = self._track_order()
        self.exchange.place_cancel_exception = asyncio.TimeoutError()
        self.async_run_with_timeout(self.exchange._execute_order_cancel(order=order))
        self.assertEqual(0, self._not_found_count(order))
        self.assertIn(order.client_order_id, self.exchange.in_flight_orders)

    def test_execute_order_cancel_timeout_without_exchange_id_counts(self):
        order = self._track_order(exchange_order_id=None)
        self.exchange.place_cancel_exception = asyncio.TimeoutError()
        self.async_run_with_timeout(self.exchange._execute_order_cancel(order=order))
        self.assertEqual(1, self._not_found_count(order))


class ExchangePyBaseCreateOrderTransientErrorTest(unittest.TestCase):
    level = 0

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.ev_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(cls.ev_loop)

    def setUp(self) -> None:
        super().setUp()
        self.log_records = []
        self.exchange = MockExchangePyBase()
        self.exchange._set_current_timestamp(1640000000.0)
        self.exchange.logger().setLevel(1)
        self.exchange.logger().addHandler(self)
        self.exchange._trading_rules["COINALPHA-HBOT"] = TradingRule(
            trading_pair="COINALPHA-HBOT",
            min_order_size=Decimal("0.01"),
            min_price_increment=Decimal("0.01"),
            min_base_amount_increment=Decimal("0.01"),
            min_notional_size=Decimal("1"),
        )

    def handle(self, record):
        self.log_records.append(record)

    def async_run_with_timeout(self, coroutine: Awaitable, timeout: float = 1):
        return self.ev_loop.run_until_complete(asyncio.wait_for(coroutine, timeout))

    def _create_order_with_error(self, error: Optional[Exception]) -> InFlightOrder:
        self.exchange.place_order_exception = error
        self.async_run_with_timeout(self.exchange._create_order(
            trade_type=TradeType.BUY,
            order_id="someClientOrderId",
            trading_pair="COINALPHA-HBOT",
            amount=Decimal("1"),
            order_type=OrderType.LIMIT,
            price=Decimal("10"),
        ))
        return self.exchange._order_tracker.fetch_order(client_order_id="someClientOrderId")

    def test_successful_create_opens_order(self):
        order = self._create_order_with_error(None)
        self.assertEqual(OrderState.OPEN, order.current_state)

    def test_timeout_on_create_keeps_order_pending(self):
        order = self._create_order_with_error(asyncio.TimeoutError())
        self.assertEqual(OrderState.PENDING_CREATE, order.current_state)
        self.assertIn(order.client_order_id, self.exchange._order_tracker.active_orders)

    def test_http_5xx_on_create_keeps_order_pending(self):
        order = self._create_order_with_error(IOError("Error executing request POST /order. HTTP status is 500."))
        self.assertEqual(OrderState.PENDING_CREATE, order.current_state)
        self.assertIn(order.client_order_id, self.exchange._order_tracker.active_orders)

    def test_server_disconnect_on_create_keeps_order_pending(self):
        order = self._create_order_with_error(aiohttp.ServerDisconnectedError())
        self.assertEqual(OrderState.PENDING_CREATE, order.current_state)
        self.assertIn(order.client_order_id, self.exchange._order_tracker.active_orders)

    def test_connection_refused_on_create_fails_order(self):
        order = self._create_order_with_error(aiohttp.ClientConnectionError("Connection refused: POST /order"))
        self.assertEqual(OrderState.FAILED, order.current_state)
        self.assertNotIn(order.client_order_id, self.exchange._order_tracker.active_orders)

    def test_http_429_on_create_fails_order(self):
        order = self._create_order_with_error(IOError("Error executing request POST /order. HTTP status is 429."))
        self.assertEqual(OrderState.FAILED, order.current_state)
        self.assertNotIn(order.client_order_id, self.exchange._order_tracker.active_orders)

    def test_http_400_on_create_fails_order(self):
        order = self._create_order_with_error(IOError("Error executing request POST /order. HTTP status is 400."))
        self.assertEqual(OrderState.FAILED, order.current_state)
        self.assertNotIn(order.client_order_id, self.exchange._order_tracker.active_orders)

    def _recovered_status(self, order: InFlightOrder, state: OrderState) -> OrderUpdate:
        return OrderUpdate(
            client_order_id=order.client_order_id,
            exchange_order_id="someExchangeOrderId",
            trading_pair="COINALPHA-HBOT",
            update_timestamp=1640000001.0,
            new_state=state,
        )

    def test_recovered_open_order_gets_exchange_id(self):
        order = self._create_order_with_error(asyncio.TimeoutError())
        self.exchange.order_status_update = self._recovered_status(order, OrderState.OPEN)

        self.async_run_with_timeout(self.exchange._update_order_status())
        self.async_run_with_timeout(asyncio.sleep(0.1))

        self.assertEqual(OrderState.OPEN, order.current_state)
        self.assertEqual("someExchangeOrderId", order.exchange_order_id)

    def test_recovered_filled_order_records_fills_before_completing(self):
        self.exchange._order_tracker.TRADE_FILLS_WAIT_TIMEOUT = 0.05
        order = self._create_order_with_error(asyncio.TimeoutError())
        self.exchange.order_status_update = self._recovered_status(order, OrderState.FILLED)
        self.exchange.trade_updates = [TradeUpdate(
            trade_id="someTradeId",
            client_order_id=order.client_order_id,
            exchange_order_id="someExchangeOrderId",
            trading_pair="COINALPHA-HBOT",
            fill_timestamp=1640000001.0,
            fill_price=Decimal("10"),
            fill_base_amount=Decimal("1"),
            fill_quote_amount=Decimal("10"),
            fee=AddedToCostTradeFee(),
        )]

        self.async_run_with_timeout(self.exchange._update_order_status())
        self.async_run_with_timeout(asyncio.sleep(0.2))

        self.assertEqual(OrderState.FILLED, order.current_state)
        self.assertEqual(Decimal("1"), order.executed_amount_base)

    def test_timeout_on_create_fails_order_when_connector_has_not_opted_in(self):
        self.exchange.recovers_unknown_order_creation = False
        order = self._create_order_with_error(asyncio.TimeoutError())
        self.assertEqual(OrderState.FAILED, order.current_state)
        self.assertNotIn(order.client_order_id, self.exchange._order_tracker.active_orders)

    def test_incomplete_response_on_create_keeps_order_pending(self):
        order = self._create_order_with_error(aiohttp.ClientPayloadError("Response payload is not completed"))
        self.assertEqual(OrderState.PENDING_CREATE, order.current_state)
        self.assertIn(order.client_order_id, self.exchange._order_tracker.active_orders)
