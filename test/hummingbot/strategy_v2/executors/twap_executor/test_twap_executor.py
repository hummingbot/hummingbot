from decimal import Decimal
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from test.logger_mixin_for_test import LoggerMixinForTest
from unittest.mock import MagicMock, PropertyMock, patch

from hummingbot.connector.exchange_py_base import ExchangePyBase
from hummingbot.connector.trading_rule import TradingRule
from hummingbot.core.data_type.common import OrderType, TradeType
from hummingbot.core.data_type.in_flight_order import InFlightOrder, OrderState, TradeUpdate
from hummingbot.core.data_type.order_candidate import OrderCandidate
from hummingbot.core.data_type.trade_fee import AddedToCostTradeFee, TokenAmount
from hummingbot.core.event.events import BuyOrderCompletedEvent, BuyOrderCreatedEvent, MarketOrderFailureEvent
from hummingbot.strategy.strategy_v2_base import StrategyV2Base
from hummingbot.strategy_v2.executors.twap_executor.data_types import TWAPExecutorConfig, TWAPMode
from hummingbot.strategy_v2.executors.twap_executor.twap_executor import TWAPExecutor
from hummingbot.strategy_v2.models.base import RunnableStatus
from hummingbot.strategy_v2.models.executors import CloseType, TrackedOrder


class TestTWAPExecutor(IsolatedAsyncioWrapperTestCase, LoggerMixinForTest):
    def setUp(self) -> None:
        super().setUp()
        self.strategy = self.create_mock_strategy()
        self.update_interval = 0.5

    @staticmethod
    def create_mock_strategy():
        market = MagicMock()
        market_info = MagicMock()
        market_info.market = market

        strategy = MagicMock(spec=StrategyV2Base)
        type(strategy).market_info = PropertyMock(return_value=market_info)
        type(strategy).trading_pair = PropertyMock(return_value="ETH-USDT")
        type(strategy).current_timestamp = PropertyMock(side_effect=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
        strategy.buy.side_effect = ["OID-BUY-1", "OID-BUY-2", "OID-BUY-3"]
        strategy.sell.side_effect = ["OID-SELL-1", "OID-SELL-2", "OID-SELL-3"]
        strategy.cancel.return_value = None
        connector = MagicMock(spec=ExchangePyBase)
        type(connector).trading_rules = PropertyMock(return_value={"ETH-USDT": TradingRule(trading_pair="ETH-USDT")})
        strategy.connectors = {
            "binance": connector,
        }
        return strategy

    def get_twap_executor_from_config(self, config: TWAPExecutorConfig):
        executor = TWAPExecutor(self.strategy, config, self.update_interval)
        self.set_loggers(loggers=[executor.logger()])
        return executor

    @property
    def twap_config_long_taker(self):
        return TWAPExecutorConfig(
            timestamp=1,
            side=TradeType.BUY,
            trading_pair="ETH-USDT",
            connector_name="binance",
            total_amount_quote=Decimal("100"),
            total_duration=10,
            order_interval=5,
            mode=TWAPMode.TAKER,
        )

    @property
    def twap_config_long_maker(self):
        return TWAPExecutorConfig(
            timestamp=1,
            side=TradeType.BUY,
            trading_pair="ETH-USDT",
            connector_name="binance",
            total_amount_quote=Decimal("100"),
            limit_order_buffer=Decimal("0.1"),
            total_duration=10,
            order_interval=5,
            mode=TWAPMode.MAKER,
            order_resubmission_time=1,
        )

    @property
    def in_flight_order_maker(self):
        return InFlightOrder(
            client_order_id="OID-BUY-1",
            exchange_order_id="EOID4",
            trading_pair=self.twap_config_long_maker.trading_pair,
            order_type=OrderType.LIMIT,
            trade_type=TradeType.SELL,
            amount=Decimal("1"),
            price=Decimal("120"),
            creation_timestamp=1,
            initial_state=OrderState.OPEN
        )

    @property
    def in_flight_order_taker(self):
        return InFlightOrder(
            client_order_id="OID-BUY-1",
            exchange_order_id="EOID4",
            trading_pair=self.twap_config_long_taker.trading_pair,
            order_type=OrderType.MARKET,
            trade_type=TradeType.BUY,
            amount=Decimal("1"),
            price=Decimal("120"),
            creation_timestamp=1,
            initial_state=OrderState.OPEN
        )

    @patch.object(TWAPExecutor, "get_price", MagicMock(return_value=Decimal("120")))
    async def test_control_task_create_order_taker(self):
        executor = self.get_twap_executor_from_config(self.twap_config_long_taker)
        executor._status = RunnableStatus.RUNNING
        await executor.control_task()
        self.assertEqual(executor._order_plan[1].order_id, "OID-BUY-1")

    @patch.object(TWAPExecutor, "get_price", MagicMock(return_value=Decimal("120")))
    async def test_control_task_create_order_maker(self):
        executor = self.get_twap_executor_from_config(self.twap_config_long_maker)
        executor._status = RunnableStatus.RUNNING
        await executor.control_task()
        self.assertEqual(executor._order_plan[1].order_id, "OID-BUY-1")

    @patch.object(TWAPExecutor, "get_price", MagicMock(return_value=Decimal("120")))
    async def test_control_refresh_order(self):
        executor = self.get_twap_executor_from_config(self.twap_config_long_maker)
        executor._status = RunnableStatus.RUNNING
        await executor.control_task()
        executor._order_plan[1].order = self.in_flight_order_maker
        await executor.control_task()
        self.assertEqual(executor._order_plan[1].order_id, "OID-BUY-3")

    @patch.object(TWAPExecutor, 'get_trading_rules')
    @patch.object(TWAPExecutor, 'adjust_order_candidates')
    async def test_validate_sufficient_balance(self, mock_adjust_order_candidates, mock_get_trading_rules):
        # Mock trading rules
        trading_rules = TradingRule(trading_pair="ETH-USDT", min_order_size=Decimal("0.1"),
                                    min_price_increment=Decimal("0.1"), min_base_amount_increment=Decimal("0.1"))
        mock_get_trading_rules.return_value = trading_rules
        executor = TWAPExecutor(self.strategy, self.twap_config_long_taker)
        # Mock order candidate
        order_candidate = OrderCandidate(
            trading_pair="ETH-USDT",
            is_maker=True,
            order_type=OrderType.LIMIT,
            order_side=TradeType.BUY,
            amount=Decimal("1"),
            price=Decimal("100")
        )
        # Test for sufficient balance
        mock_adjust_order_candidates.return_value = [order_candidate]
        await executor.validate_sufficient_balance()
        self.assertNotEqual(executor.close_type, CloseType.INSUFFICIENT_BALANCE)

        # Test for insufficient balance
        order_candidate.amount = Decimal("0")
        mock_adjust_order_candidates.return_value = [order_candidate]
        await executor.validate_sufficient_balance()
        self.assertEqual(executor.close_type, CloseType.INSUFFICIENT_BALANCE)
        self.assertEqual(executor.status, RunnableStatus.TERMINATED)

    async def test_evaluate_all_orders_closed(self):
        executor = self.get_twap_executor_from_config(self.twap_config_long_taker)
        await executor.evaluate_all_orders_closed()
        self.assertEqual(executor.status, RunnableStatus.TERMINATED)

    async def test_early_stop(self):
        executor = self.get_twap_executor_from_config(self.twap_config_long_taker)
        executor._status = RunnableStatus.RUNNING
        executor.early_stop()
        self.assertEqual(executor.status, RunnableStatus.SHUTTING_DOWN)
        self.assertEqual(executor.close_type, CloseType.EARLY_STOP)

    async def test_early_stop_keep_position_true(self):
        executor = self.get_twap_executor_from_config(self.twap_config_long_taker)
        executor._status = RunnableStatus.RUNNING
        executor.early_stop(keep_position=True)
        self.assertEqual(executor.status, RunnableStatus.SHUTTING_DOWN)
        self.assertEqual(executor.close_type, CloseType.POSITION_HOLD)

    async def test_early_stop_keep_position_false(self):
        executor = self.get_twap_executor_from_config(self.twap_config_long_taker)
        executor._status = RunnableStatus.RUNNING
        executor.early_stop(keep_position=False)
        self.assertEqual(executor.status, RunnableStatus.SHUTTING_DOWN)
        self.assertEqual(executor.close_type, CloseType.EARLY_STOP)

    @patch.object(TWAPExecutor, "get_in_flight_order")
    def test_process_order_created_event(self, mock_get_in_flight_order):
        mock_get_in_flight_order.return_value = self.in_flight_order_taker
        event = BuyOrderCreatedEvent(
            timestamp=1,
            type=OrderType.MARKET,
            trading_pair="ETH-USDT",
            amount=Decimal("1"),
            price=Decimal("100"),
            order_id="OID-BUY-1",
            creation_timestamp=1
        )
        executor = self.get_twap_executor_from_config(self.twap_config_long_taker)
        executor._status = RunnableStatus.RUNNING
        executor._order_plan[1] = TrackedOrder("OID-BUY-1")
        executor.process_order_created_event(1, self.strategy.connectors["binance"], event)
        self.assertEqual(executor._order_plan[1].order_id, "OID-BUY-1")
        self.assertEqual(executor._order_plan[1].order, self.in_flight_order_taker)

    def test_process_order_failed_event(self):
        executor = self.get_twap_executor_from_config(self.twap_config_long_taker)
        event = MarketOrderFailureEvent(timestamp=1, order_id="OID-BUY-1", order_type=OrderType.MARKET)
        executor._status = RunnableStatus.RUNNING
        executor._order_plan[1] = TrackedOrder("OID-BUY-1")
        executor.process_order_failed_event(1, self.strategy.connectors["binance"], event)
        self.assertEqual(executor._order_plan[1], None)

    @patch.object(TWAPExecutor, "get_price", MagicMock(return_value=Decimal("144")))
    def test_trade_pnl_pct(self):
        executor = self.get_twap_executor_from_config(self.twap_config_long_taker)
        executor._order_plan[1] = TrackedOrder("OID-BUY-1")
        executor._order_plan[1].order = self.in_flight_order_taker
        executor._order_plan[1].order.update_with_trade_update(
            TradeUpdate(
                trade_id="1",
                client_order_id="OID-SELL-1",
                exchange_order_id="EOID4",
                trading_pair="ETH-USDT",
                fill_price=Decimal("120"),
                fill_base_amount=Decimal("1"),
                fill_quote_amount=Decimal("120"),
                fee=AddedToCostTradeFee(flat_fees=[TokenAmount(token="USDT", amount=Decimal("0.2"))]),
                fill_timestamp=10,
            )
        )
        self.assertEqual(executor.trade_pnl_pct, Decimal("0.2"))

    def test_force_stop_with_position_hold_holds_executed_orders(self):
        """A forced stop hands over every tracked order that has executed anything."""
        executor = self.get_twap_executor_from_config(self.twap_config_long_taker)
        executor._status = RunnableStatus.SHUTTING_DOWN

        filled = self.in_flight_order_taker
        filled.executed_amount_base = Decimal("0.4")
        tracked_filled = TrackedOrder("OID-BUY-1")
        tracked_filled.order = filled
        executor._order_plan = {1: tracked_filled, 2: None}

        refreshed = InFlightOrder(
            client_order_id="OID-REFRESHED",
            trading_pair=self.twap_config_long_taker.trading_pair,
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            amount=Decimal("1"),
            price=Decimal("119"),
            creation_timestamp=1,
            initial_state=OrderState.OPEN
        )
        tracked_refreshed = TrackedOrder("OID-REFRESHED")
        tracked_refreshed.order = refreshed
        executor._refreshed_orders = [tracked_refreshed]

        executor.force_stop_with_position_hold()

        self.assertEqual(executor.close_type, CloseType.POSITION_HOLD)
        self.assertEqual(executor.status, RunnableStatus.TERMINATED)
        held_ids = {order["client_order_id"] for order in executor._held_position_orders}
        self.assertEqual(held_ids, {"OID-BUY-1"})

    def _filled_buy_order(self, order_id: str, amount: Decimal, price: Decimal) -> InFlightOrder:
        order = InFlightOrder(
            client_order_id=order_id,
            exchange_order_id=f"E-{order_id}",
            trading_pair="ETH-USDT",
            order_type=OrderType.MARKET,
            trade_type=TradeType.BUY,
            amount=amount,
            price=price,
            creation_timestamp=1,
            initial_state=OrderState.OPEN
        )
        order.update_with_trade_update(
            TradeUpdate(
                trade_id=f"T-{order_id}",
                client_order_id=order_id,
                exchange_order_id=f"E-{order_id}",
                trading_pair="ETH-USDT",
                fill_price=price,
                fill_base_amount=amount,
                fill_quote_amount=amount * price,
                fee=AddedToCostTradeFee(),
                fill_timestamp=1,
            )
        )
        return order

    def test_process_order_failed_event_keeps_the_rest_of_the_order_plan(self):
        type(self.strategy).current_timestamp = PropertyMock(return_value=1)
        executor = self.get_twap_executor_from_config(self.twap_config_long_taker)
        executor._status = RunnableStatus.RUNNING
        self.assertEqual(list(executor._order_plan.keys()), [1, 6, 11])
        first_order = TrackedOrder("OID-BUY-1")
        first_order.order = self._filled_buy_order("OID-BUY-1", Decimal("1"), Decimal("100"))
        executor._order_plan[1] = first_order
        failed_order = TrackedOrder("OID-BUY-2")
        executor._order_plan[6] = failed_order

        event = MarketOrderFailureEvent(timestamp=6, order_id="OID-BUY-2", order_type=OrderType.MARKET)
        executor.process_order_failed_event(1, self.strategy.connectors["binance"], event)

        self.assertEqual(executor._order_plan, {1: first_order, 6: None, 11: None})
        self.assertEqual(executor._failed_orders, [failed_order])
        self.assertEqual(executor.get_total_executed_amount(), Decimal("1"))

    @patch.object(TWAPExecutor, "get_in_flight_order")
    def test_order_events_skip_slots_without_an_order(self, mock_get_in_flight_order):
        type(self.strategy).current_timestamp = PropertyMock(return_value=1)
        executor = self.get_twap_executor_from_config(self.twap_config_long_taker)
        executor._status = RunnableStatus.RUNNING
        # The first slot was freed by a failure while the second one already holds an order
        executor._order_plan[6] = TrackedOrder("OID-BUY-2")
        in_flight_order = self._filled_buy_order("OID-BUY-2", Decimal("1"), Decimal("100"))
        mock_get_in_flight_order.return_value = in_flight_order
        connector = self.strategy.connectors["binance"]

        created_event = BuyOrderCreatedEvent(timestamp=6, type=OrderType.MARKET, trading_pair="ETH-USDT",
                                             amount=Decimal("1"), price=Decimal("100"), order_id="OID-BUY-2",
                                             creation_timestamp=6)
        executor.process_order_created_event(1, connector, created_event)
        self.assertEqual(executor._order_plan[6].order, in_flight_order)

        completed_event = BuyOrderCompletedEvent(timestamp=6, order_id="OID-BUY-2", base_asset="ETH",
                                                 quote_asset="USDT", base_asset_amount=Decimal("1"),
                                                 quote_asset_amount=Decimal("100"), order_type=OrderType.MARKET)
        executor.process_order_completed_event(1, connector, completed_event)

        # Events of orders the executor does not own (e.g. another executor on the same connector)
        foreign_failure = MarketOrderFailureEvent(timestamp=6, order_id="OTHER-OID", order_type=OrderType.MARKET)
        executor.process_order_failed_event(1, connector, foreign_failure)
        self.assertEqual(executor._failed_orders, [])
        self.assertEqual(executor._current_retries, 0)
        self.assertEqual(executor.status, RunnableStatus.RUNNING)

    @patch.object(TWAPExecutor, "get_price", MagicMock(return_value=Decimal("100")))
    async def test_control_task_places_every_order_after_a_failed_order(self):
        current_timestamp = PropertyMock(return_value=1)
        type(self.strategy).current_timestamp = current_timestamp
        self.strategy.buy.side_effect = ["OID-BUY-1", "OID-BUY-2", "OID-BUY-3", "OID-BUY-4"]
        config = TWAPExecutorConfig(timestamp=1, side=TradeType.BUY, trading_pair="ETH-USDT", connector_name="binance",
                                    total_amount_quote=Decimal("300"), total_duration=10, order_interval=5,
                                    mode=TWAPMode.TAKER)
        executor = self.get_twap_executor_from_config(config)
        executor._status = RunnableStatus.RUNNING
        connector = self.strategy.connectors["binance"]

        await executor.control_task()
        executor._order_plan[1].order = self._filled_buy_order("OID-BUY-1", Decimal("1"), Decimal("100"))

        current_timestamp.return_value = 6
        await executor.control_task()
        failure = MarketOrderFailureEvent(timestamp=6, order_id="OID-BUY-2", order_type=OrderType.MARKET)
        executor.process_order_failed_event(1, connector, failure)

        current_timestamp.return_value = 7
        await executor.control_task()
        self.assertEqual(executor._order_plan[6].order_id, "OID-BUY-3")
        executor._order_plan[6].order = self._filled_buy_order("OID-BUY-3", Decimal("1"), Decimal("100"))
        await executor.control_task()
        self.assertEqual(executor.status, RunnableStatus.RUNNING)

        current_timestamp.return_value = 11
        await executor.control_task()
        self.assertEqual(executor._order_plan[11].order_id, "OID-BUY-4")
        self.assertEqual(self.strategy.buy.call_args.args[2], Decimal("1"))
        executor._order_plan[11].order = self._filled_buy_order("OID-BUY-4", Decimal("1"), Decimal("100"))
        await executor.control_task()

        self.assertEqual(executor.status, RunnableStatus.SHUTTING_DOWN)
        self.assertEqual(executor.get_total_executed_amount(), Decimal("3"))
        self.assertEqual(executor.filled_amount_quote, Decimal("300"))
