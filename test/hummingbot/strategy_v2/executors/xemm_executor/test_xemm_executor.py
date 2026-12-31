from decimal import Decimal
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from test.logger_mixin_for_test import LoggerMixinForTest
from unittest.mock import AsyncMock, MagicMock, Mock, PropertyMock, patch

import hummingbot.core.rate_oracle.utils as rate_oracle_utils
from hummingbot.connector.exchange_py_base import ExchangePyBase
from hummingbot.connector.trading_rule import TradingRule
from hummingbot.core.data_type.common import OrderType, TradeType
from hummingbot.core.data_type.in_flight_order import InFlightOrder, OrderState
from hummingbot.core.data_type.order_candidate import OrderCandidate
from hummingbot.core.event.events import (
    BuyOrderCompletedEvent,
    BuyOrderCreatedEvent,
    MarketOrderFailureEvent,
    OrderCancelledEvent,
    OrderFilledEvent,
    SellOrderCompletedEvent,
)
from hummingbot.strategy.order_tracker import OrderTracker
from hummingbot.strategy.strategy_v2_base import StrategyV2Base
from hummingbot.strategy_v2.executors.data_types import ConnectorPair
from hummingbot.strategy_v2.executors.xemm_executor.data_types import XEMMExecutorConfig
from hummingbot.strategy_v2.executors.xemm_executor.xemm_executor import XEMMExecutor
from hummingbot.strategy_v2.models.base import RunnableStatus
from hummingbot.strategy_v2.models.executors import CloseType, TrackedOrder


class TestXEMMExecutor(IsolatedAsyncioWrapperTestCase, LoggerMixinForTest):
    def setUp(self):
        super().setUp()
        self.strategy = self.create_mock_strategy()
        self.xemm_base_config = self.base_config_long
        self.update_interval = 0.5
        self.executor = XEMMExecutor(self.strategy, self.xemm_base_config, self.update_interval)
        self.set_loggers(loggers=[self.executor.logger()])

    @property
    def base_config_long(self) -> XEMMExecutorConfig:
        return XEMMExecutorConfig(
            timestamp=1234,
            buying_market=ConnectorPair(connector_name='binance', trading_pair='ETH-USDT'),
            selling_market=ConnectorPair(connector_name='kucoin', trading_pair='ETH-USDT'),
            maker_side=TradeType.BUY,
            order_amount=Decimal('100'),
            min_profitability=Decimal('0.01'),
            target_profitability=Decimal('0.015'),
            max_profitability=Decimal('0.02'),
        )

    @property
    def base_config_short(self) -> XEMMExecutorConfig:
        return XEMMExecutorConfig(
            timestamp=1234,
            buying_market=ConnectorPair(connector_name='binance', trading_pair='ETH-USDT'),
            selling_market=ConnectorPair(connector_name='kucoin', trading_pair='ETH-USDT'),
            maker_side=TradeType.SELL,
            order_amount=Decimal('100'),
            min_profitability=Decimal('0.01'),
            target_profitability=Decimal('0.015'),
            max_profitability=Decimal('0.02'),
        )

    @staticmethod
    def create_mock_strategy():
        market = MagicMock()
        market_info = MagicMock()
        market_info.market = market

        strategy = MagicMock(spec=StrategyV2Base)
        type(strategy).market_info = PropertyMock(return_value=market_info)
        type(strategy).trading_pair = PropertyMock(return_value="ETH-USDT")
        strategy.buy.side_effect = ["OID-BUY-1", "OID-BUY-2", "OID-BUY-3"]
        strategy.sell.side_effect = ["OID-SELL-1", "OID-SELL-2", "OID-SELL-3"]
        strategy.cancel.return_value = None
        binance_connector = MagicMock(spec=ExchangePyBase)
        binance_connector.supported_order_types = MagicMock(return_value=[OrderType.LIMIT, OrderType.MARKET])
        kucoin_connector = MagicMock(spec=ExchangePyBase)
        kucoin_connector.supported_order_types = MagicMock(return_value=[OrderType.LIMIT, OrderType.MARKET])
        # An order the connector does not track yet is returned as None.
        binance_connector._order_tracker = MagicMock()
        binance_connector._order_tracker.fetch_order.return_value = None
        kucoin_connector._order_tracker = MagicMock()
        kucoin_connector._order_tracker.fetch_order.return_value = None
        for connector in (binance_connector, kucoin_connector):
            connector.trading_rules = {"ETH-USDT": TradingRule(
                trading_pair="ETH-USDT", min_order_size=Decimal("1"), min_notional_size=Decimal("10"))}
            connector.quantize_order_amount.side_effect = lambda trading_pair, amount: amount
            connector.get_price.return_value = Decimal("100")
        strategy.connectors = {
            "binance": binance_connector,
            "kucoin": kucoin_connector,
        }
        return strategy

    def _tx_cost_assets(self, buying_pair: str, selling_pair: str):
        config = XEMMExecutorConfig(
            timestamp=1234,
            buying_market=ConnectorPair(connector_name='binance', trading_pair=buying_pair),
            selling_market=ConnectorPair(connector_name='kucoin', trading_pair=selling_pair),
            maker_side=TradeType.BUY,
            order_amount=Decimal('100'),
            min_profitability=Decimal('0.01'),
            target_profitability=Decimal('0.015'),
            max_profitability=Decimal('0.02'),
        )
        executor = XEMMExecutor(self.strategy, config, self.update_interval)
        with patch.object(XEMMExecutor, "get_tx_cost_in_asset", new=AsyncMock(return_value=Decimal("0"))) as tx_cost:
            self.run_async_with_timeout(executor.update_tx_costs())
        return [call.kwargs["asset"] for call in tx_cost.call_args_list]

    def test_tx_costs_keep_the_symbol_of_a_token_that_starts_with_w(self):
        # WLFI, WIF and WLD are not wrapped tokens: the costs must be asked in the full symbol.
        for token in ("WLFI", "WIF", "WLD"):
            self.assertEqual([token, token], self._tx_cost_assets(f"{token}-USDT", f"{token}-USDT"))

    def test_tx_costs_use_the_asset_a_mapped_token_stands_for(self):
        self.assertEqual(["ETH", "ETH"], self._tx_cost_assets("WETH-USDT", "ETH-USDT"))
        equivalent_tokens = {"binance:UFOO": "FOO"}
        with patch.object(rate_oracle_utils, "EQUIVALENT_TOKENS", equivalent_tokens):
            self.assertEqual(["FOO", "FOO"], self._tx_cost_assets("UFOO-USDT", "FOO-USDT"))

    def test_is_arbitrage_valid(self):
        self.assertTrue(self.executor.is_arbitrage_valid('ETH-USDT', 'ETH-USDT'))
        self.assertTrue(self.executor.is_arbitrage_valid('ETH-BUSD', 'ETH-USDT'))
        self.assertTrue(self.executor.is_arbitrage_valid('ETH-USDT', 'WETH-USDT'))
        self.assertFalse(self.executor.is_arbitrage_valid('ETH-USDT', 'BTC-USDT'))
        self.assertTrue(self.executor.is_arbitrage_valid('ETH-USDT', 'ETH-BTC'))

    def test_net_pnl_long(self):
        self.executor._status = RunnableStatus.TERMINATED
        self.executor.maker_order = Mock(spec=TrackedOrder)
        self.executor.taker_order = Mock(spec=TrackedOrder)
        self.executor.maker_order.executed_amount_base = Decimal('1')
        self.executor.taker_order.executed_amount_base = Decimal('1')
        self.executor.maker_order.average_executed_price = Decimal('100')
        self.executor.taker_order.average_executed_price = Decimal('200')
        self.executor.maker_order.cum_fees_quote = Decimal('1')
        self.executor.taker_order.cum_fees_quote = Decimal('1')
        self.assertEqual(self.executor.net_pnl_quote, Decimal('98'))
        self.assertEqual(self.executor.net_pnl_pct, Decimal('0.98'))

    def test_net_pnl_short(self):
        executor = XEMMExecutor(self.strategy, self.base_config_short, self.update_interval)
        executor._status = RunnableStatus.TERMINATED
        executor.maker_order = Mock(spec=TrackedOrder)
        executor.taker_order = Mock(spec=TrackedOrder)
        executor.maker_order.executed_amount_base = Decimal('1')
        executor.taker_order.executed_amount_base = Decimal('1')
        executor.maker_order.average_executed_price = Decimal('100')
        executor.taker_order.average_executed_price = Decimal('200')
        executor.maker_order.cum_fees_quote = Decimal('1')
        executor.taker_order.cum_fees_quote = Decimal('1')
        self.assertEqual(executor.net_pnl_quote, Decimal('98'))
        self.assertEqual(executor.net_pnl_pct, Decimal('0.98'))

    @patch.object(XEMMExecutor, 'get_trading_rules')
    @patch.object(XEMMExecutor, 'adjust_order_candidates')
    async def test_validate_sufficient_balance(self, mock_adjust_order_candidates, mock_get_trading_rules):
        # Mock trading rules
        trading_rules = TradingRule(trading_pair="ETH-USDT", min_order_size=Decimal("0.1"),
                                    min_price_increment=Decimal("0.1"), min_base_amount_increment=Decimal("0.1"))
        mock_get_trading_rules.return_value = trading_rules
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
        await self.executor.validate_sufficient_balance()
        self.assertNotEqual(self.executor.close_type, CloseType.INSUFFICIENT_BALANCE)

        # Test for insufficient balance
        order_candidate.amount = Decimal("0")
        mock_adjust_order_candidates.return_value = [order_candidate]
        await self.executor.validate_sufficient_balance()
        self.assertEqual(self.executor.close_type, CloseType.INSUFFICIENT_BALANCE)
        self.assertEqual(self.executor.status, RunnableStatus.TERMINATED)

    @patch.object(XEMMExecutor, "get_resulting_price_for_amount")
    @patch.object(XEMMExecutor, "get_tx_cost_in_asset")
    async def test_control_task_running_order_not_placed(self, tx_cost_mock, resulting_price_mock):
        tx_cost_mock.return_value = Decimal('0.01')
        resulting_price_mock.return_value = Decimal("100")
        self.executor._status = RunnableStatus.RUNNING
        await self.executor.control_task()
        # Calculate expected maker target price using the new formula:
        # maker_price = taker_price / (1 + target_profitability + tx_cost_pct)
        # tx_cost_pct = (0.01 + 0.01) / 100 = 0.0002
        # maker_price = 100 / (1 + 0.015 + 0.0002) = 100 / 1.0152
        expected_price = Decimal("100") / (Decimal("1") + Decimal("0.015") + Decimal("0.02") / Decimal("100"))
        self.assertEqual(self.executor._status, RunnableStatus.RUNNING)
        self.assertEqual(self.executor.maker_order.order_id, "OID-BUY-1")
        self.assertEqual(self.executor._maker_target_price, expected_price)

    @patch.object(XEMMExecutor, "get_resulting_price_for_amount")
    @patch.object(XEMMExecutor, "get_tx_cost_in_asset")
    async def test_control_task_running_order_not_placed_sell_side(self, tx_cost_mock, resulting_price_mock):
        # Test maker SELL side (taker BUY) to cover line 155
        executor = XEMMExecutor(self.strategy, self.base_config_short, self.update_interval)
        tx_cost_mock.return_value = Decimal('0.01')
        resulting_price_mock.return_value = Decimal("100")
        executor._status = RunnableStatus.RUNNING
        await executor.control_task()
        # Calculate expected maker target price using the new formula for SELL side:
        # maker_price = taker_price / (1 - target_profitability - tx_cost_pct)
        # tx_cost_pct = (0.01 + 0.01) / 100 = 0.0002
        # maker_price = 100 / (1 - 0.015 - 0.0002) = 100 / 0.9848
        expected_price = Decimal("100") / (Decimal("1") - Decimal("0.015") - Decimal("0.02") / Decimal("100"))
        self.assertEqual(executor._status, RunnableStatus.RUNNING)
        self.assertEqual(executor.maker_order.order_id, "OID-SELL-1")
        self.assertEqual(executor._maker_target_price, expected_price)

    @patch.object(XEMMExecutor, "get_resulting_price_for_amount")
    @patch.object(XEMMExecutor, "get_tx_cost_in_asset")
    async def test_control_task_running_order_placed_refresh_condition_min_profitability(self, tx_cost_mock,
                                                                                         resulting_price_mock):
        tx_cost_mock.return_value = Decimal('0.01')
        resulting_price_mock.return_value = Decimal("100")
        self.executor._status = RunnableStatus.RUNNING
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        self.executor.maker_order.order = InFlightOrder(
            creation_timestamp=1234,
            trading_pair="ETH-USDT",
            client_order_id="OID-BUY-1",
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            amount=Decimal("100"),
            price=Decimal("99.5"),
            initial_state=OrderState.OPEN,
        )
        await self.executor.control_task()
        self.assertEqual(self.executor._status, RunnableStatus.RUNNING)
        # The order stays tracked until the exchange confirms the cancel.
        self.assertIsNotNone(self.executor.maker_order)
        self.strategy.cancel.assert_called_once_with("binance", "ETH-USDT", "OID-BUY-1")
        self.executor.process_order_canceled_event(
            1, MagicMock(), OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-1"))
        self.assertEqual(self.executor.maker_order, None)

    @patch.object(XEMMExecutor, "get_resulting_price_for_amount")
    @patch.object(XEMMExecutor, "get_tx_cost_in_asset")
    async def test_control_task_running_order_placed_refresh_condition_max_profitability(self, tx_cost_mock,
                                                                                         resulting_price_mock):
        tx_cost_mock.return_value = Decimal('0.01')
        resulting_price_mock.return_value = Decimal("103")
        self.executor._status = RunnableStatus.RUNNING
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        self.executor.maker_order.order = InFlightOrder(
            creation_timestamp=1234,
            trading_pair="ETH-USDT",
            client_order_id="OID-BUY-1",
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            amount=Decimal("100"),
            price=Decimal("99.5"),
            initial_state=OrderState.OPEN,
        )
        await self.executor.control_task()
        self.assertEqual(self.executor._status, RunnableStatus.RUNNING)
        # The order stays tracked until the exchange confirms the cancel.
        self.assertIsNotNone(self.executor.maker_order)
        self.strategy.cancel.assert_called_once_with("binance", "ETH-USDT", "OID-BUY-1")
        self.executor.process_order_canceled_event(
            1, MagicMock(), OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-1"))
        self.assertEqual(self.executor.maker_order, None)

    async def test_control_task_shut_down_process(self):
        self.executor.maker_order = Mock(spec=TrackedOrder)
        self.executor.maker_order.order_id = "OID-BUY-1"
        self.executor.maker_order.is_done = True
        self.executor._record_maker_order_closed(self.executor.maker_order, Decimal("0"))
        self.executor.taker_order = Mock(spec=TrackedOrder)
        self.executor.taker_order.is_done = True
        self.executor._status = RunnableStatus.SHUTTING_DOWN
        await self.executor.control_task()
        self.assertEqual(self.executor._status, RunnableStatus.TERMINATED)

    @patch.object(XEMMExecutor, "get_in_flight_order")
    def test_process_order_created_event(self, in_flight_order_mock):
        self.executor._status = RunnableStatus.RUNNING
        in_flight_order_mock.side_effect = [
            InFlightOrder(
                client_order_id="OID-BUY-1",
                creation_timestamp=1234,
                trading_pair="ETH-USDT",
                order_type=OrderType.LIMIT,
                trade_type=TradeType.BUY,
                amount=Decimal("100"),
                price=Decimal("100"),
            ),
            InFlightOrder(
                client_order_id="OID-SELL-1",
                creation_timestamp=1234,
                trading_pair="ETH-USDT",
                order_type=OrderType.MARKET,
                trade_type=TradeType.SELL,
                amount=Decimal("100"),
                price=Decimal("100"),
            )
        ]

        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        self.executor.taker_order = TrackedOrder(order_id="OID-SELL-1")
        buy_order_created_event = BuyOrderCreatedEvent(
            timestamp=1234,
            type=OrderType.LIMIT,
            creation_timestamp=1233,
            order_id="OID-BUY-1",
            trading_pair="ETH-USDT",
            amount=Decimal("100"),
            price=Decimal("100"),
        )
        sell_order_created_event = BuyOrderCreatedEvent(
            timestamp=1234,
            type=OrderType.MARKET,
            creation_timestamp=1233,
            order_id="OID-SELL-1",
            trading_pair="ETH-USDT",
            amount=Decimal("100"),
            price=Decimal("100"),
        )
        self.assertEqual(self.executor.maker_order.order, None)
        self.assertEqual(self.executor.taker_order.order, None)
        self.executor.process_order_created_event(1, MagicMock(), buy_order_created_event)
        self.assertEqual(self.executor.maker_order.order.client_order_id, "OID-BUY-1")
        self.executor.process_order_created_event(1, MagicMock(), sell_order_created_event)
        self.assertEqual(self.executor.taker_order.order.client_order_id, "OID-SELL-1")

    def test_process_order_completed_event(self):
        self.executor._status = RunnableStatus.RUNNING
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        self.assertEqual(self.executor.taker_order, None)
        buy_order_created_event = BuyOrderCompletedEvent(
            base_asset="ETH",
            quote_asset="USDT",
            base_asset_amount=Decimal("100"),
            quote_asset_amount=Decimal("100"),
            order_type=OrderType.LIMIT,
            timestamp=1234,
            order_id="OID-BUY-1",
        )
        self.executor.process_order_completed_event(1, MagicMock(), buy_order_created_event)
        self.assertEqual(self.executor.status, RunnableStatus.SHUTTING_DOWN)
        self.assertEqual(self.executor.taker_order.order_id, "OID-SELL-1")

    async def _request_maker_cancel(self):
        self.executor._status = RunnableStatus.RUNNING
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        self.executor._tx_cost_pct = Decimal("0")
        self.executor._current_trade_profitability = Decimal("0.03")
        self.strategy.current_timestamp = 1000.0
        with patch.object(self.executor, "update_current_trade_profitability", new=AsyncMock()):
            await self.executor.control_update_maker_order()

    async def test_cancel_request_keeps_maker_order_tracked(self):
        # The maker order must stay tracked until the exchange confirms the cancel.
        # Clearing it immediately drops a fill that wins the cancel/fill race.
        await self._request_maker_cancel()
        self.strategy.cancel.assert_called_once_with("binance", "ETH-USDT", "OID-BUY-1")
        self.assertIsNotNone(self.executor.maker_order)

    async def test_fill_after_cancel_request_is_still_hedged(self):
        await self._request_maker_cancel()
        completed_event = BuyOrderCompletedEvent(
            base_asset="ETH",
            quote_asset="USDT",
            base_asset_amount=Decimal("100"),
            quote_asset_amount=Decimal("100"),
            order_type=OrderType.LIMIT,
            timestamp=1234,
            order_id="OID-BUY-1",
        )
        self.executor.process_order_completed_event(1, MagicMock(), completed_event)
        self.assertEqual(self.executor.status, RunnableStatus.SHUTTING_DOWN)
        self.assertEqual(self.executor.taker_order.order_id, "OID-SELL-1")

    async def test_cancel_confirmation_clears_maker_order(self):
        await self._request_maker_cancel()
        cancel_event = OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-1")
        self.executor.process_order_canceled_event(1, MagicMock(), cancel_event)
        self.assertIsNone(self.executor.maker_order)

        completed_event = BuyOrderCompletedEvent(
            base_asset="ETH",
            quote_asset="USDT",
            base_asset_amount=Decimal("100"),
            quote_asset_amount=Decimal("100"),
            order_type=OrderType.LIMIT,
            timestamp=1234,
            order_id="OID-BUY-1",
        )
        self.executor.process_order_completed_event(1, MagicMock(), completed_event)
        self.assertIsNone(self.executor.taker_order)

    async def test_partial_fill_on_cancel_confirmation_is_hedged(self):
        self.executor._status = RunnableStatus.RUNNING
        self.executor.maker_order = Mock(spec=TrackedOrder)
        self.executor.maker_order.order_id = "OID-BUY-1"
        self.executor.maker_order.executed_amount_base = Decimal("40")
        self.executor._tx_cost_pct = Decimal("0")
        self.executor._current_trade_profitability = Decimal("0.03")
        self.strategy.current_timestamp = 1000.0
        with patch.object(self.executor, "update_current_trade_profitability", new=AsyncMock()):
            await self.executor.control_update_maker_order()

        cancel_event = OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-1")
        self.executor.process_order_canceled_event(1, MagicMock(), cancel_event)
        self.assertEqual(self.executor.status, RunnableStatus.SHUTTING_DOWN)
        self.assertEqual(self.executor.taker_order.order_id, "OID-SELL-1")
        self.assertEqual(self.strategy.sell.call_args.args[2], Decimal("40"))

    def test_process_order_failed_event(self):
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        maker_failure_event = MarketOrderFailureEvent(
            timestamp=1234,
            order_id="OID-BUY-1",
            order_type=OrderType.LIMIT,
        )
        self.executor.process_order_failed_event(1, MagicMock(), maker_failure_event)
        self.assertEqual(self.executor.maker_order, None)

    def test_taker_retry_hedges_only_the_unhedged_amount(self):
        # A partial maker fill of 40 is hedged. If that hedge is rejected, the retry
        # must hedge 40 again, not the configured order amount (100).
        self.executor._status = RunnableStatus.RUNNING
        self.executor.maker_order = Mock(spec=TrackedOrder)
        self.executor.maker_order.order_id = "OID-BUY-1"
        self.executor.maker_order.executed_amount_base = Decimal("40")
        self.executor.process_order_canceled_event(
            1, MagicMock(), OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-1"))
        self.assertEqual(self.executor.taker_order.order_id, "OID-SELL-1")
        self.assertEqual(self.strategy.sell.call_args.args[2], Decimal("40"))

        taker_failure_event = MarketOrderFailureEvent(
            timestamp=1234, order_id="OID-SELL-1", order_type=OrderType.MARKET)
        self.executor.process_order_failed_event(1, MagicMock(), taker_failure_event)
        self.assertEqual(self.executor.taker_order.order_id, "OID-SELL-2")
        self.assertEqual(self.strategy.sell.call_args.args[2], Decimal("40"))

    @staticmethod
    def _filled_event(order_id: str, amount: Decimal) -> OrderFilledEvent:
        return OrderFilledEvent(
            timestamp=1234,
            order_id=order_id,
            trading_pair="ETH-USDT",
            trade_type=TradeType.SELL,
            order_type=OrderType.MARKET,
            price=Decimal("100"),
            amount=amount,
            trade_fee=MagicMock(),
        )

    def test_late_fill_after_cancel_is_hedged(self):
        # The cancel is confirmed with no fills yet; the fills arrive afterwards and
        # must still be hedged, in deltas, without over-hedging.
        self.executor._status = RunnableStatus.RUNNING
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        self.executor.process_order_canceled_event(
            1, MagicMock(), OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-1"))
        self.assertIsNone(self.executor.maker_order)

        self.executor.process_order_filled_event(1, MagicMock(), self._filled_event("OID-BUY-1", Decimal("40")))
        self.assertEqual(self.executor.taker_order.order_id, "OID-SELL-1")
        self.assertEqual(self.strategy.sell.call_args.args[2], Decimal("40"))

        # A second late fill while the hedge is in flight waits for it to complete.
        self.executor.process_order_filled_event(1, MagicMock(), self._filled_event("OID-BUY-1", Decimal("30")))
        self.assertEqual(self.strategy.sell.call_count, 1)

        taker_completed = SellOrderCompletedEvent(
            base_asset="ETH", quote_asset="USDT", base_asset_amount=Decimal("40"),
            quote_asset_amount=Decimal("4000"), order_type=OrderType.MARKET,
            timestamp=1234, order_id="OID-SELL-1")
        self.executor.process_order_completed_event(1, MagicMock(), taker_completed)
        self.assertEqual(self.strategy.sell.call_count, 2)
        self.assertEqual(self.strategy.sell.call_args.args[2], Decimal("30"))

    def test_cancel_hedges_fills_fetched_from_the_exchange(self):
        # A REST cancel can confirm CANCELED before the fills are fetched. The final
        # executed amount from the in-flight order must drive the hedge amount.
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        in_flight_order = MagicMock()
        in_flight_order.executed_amount_base = Decimal("40")
        with patch.object(self.executor, "get_in_flight_order", return_value=in_flight_order):
            self.executor.process_order_canceled_event(
                1, MagicMock(), OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-1"))
        self.assertEqual(self.strategy.sell.call_args.args[2], Decimal("40"))

    async def test_cancel_retry_is_not_swallowed_by_the_strategy_cancel_gate(self):
        # The strategy drops a repeated cancel for the same order for 60 s. The
        # executor's retry must happen after that window, not be silently ignored.
        order_tracker = OrderTracker()
        actual_cancels = []

        def cancel(connector, trading_pair, order_id):
            order_tracker.tick(self.strategy.current_timestamp)
            if order_tracker.check_and_track_cancel(order_id):
                actual_cancels.append(self.strategy.current_timestamp)

        self.strategy.cancel.side_effect = cancel
        self.executor._status = RunnableStatus.RUNNING
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        self.executor.maker_order.order = InFlightOrder(
            creation_timestamp=1234,
            trading_pair="ETH-USDT",
            client_order_id="OID-BUY-1",
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            amount=Decimal("100"),
            price=Decimal("99.5"),
            initial_state=OrderState.OPEN,
        )
        self.executor._tx_cost_pct = Decimal("0")
        self.executor._current_trade_profitability = Decimal("0.03")
        with patch.object(self.executor, "update_current_trade_profitability", new=AsyncMock()):
            for timestamp in (1000.0, 1030.0, 1060.0, 1065.0):
                self.strategy.current_timestamp = timestamp
                await self.executor.control_update_maker_order()
        self.assertEqual(actual_cancels, [1000.0, 1065.0])

    def _in_flight_order(self, order_id: str, trade_type: TradeType, executed: Decimal, price: Decimal,
                         state: OrderState) -> InFlightOrder:
        order = InFlightOrder(
            creation_timestamp=1234,
            trading_pair="ETH-USDT",
            client_order_id=order_id,
            order_type=OrderType.LIMIT,
            trade_type=trade_type,
            amount=Decimal("100"),
            price=price,
            initial_state=state,
        )
        order.executed_amount_base = executed
        order.executed_amount_quote = executed * price
        return order

    async def test_late_fill_cancels_the_replacement_maker_order(self):
        # The first maker order is cancelled with no fills and a replacement is posted.
        # A late fill of the first order is hedged and shuts the executor down, so the
        # replacement must be cancelled: nothing reprices it any more.
        self.strategy.current_timestamp = 1000.0
        self.executor._status = RunnableStatus.RUNNING
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        self.executor.process_order_canceled_event(
            1, MagicMock(), OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-1"))
        self.assertIsNone(self.executor.maker_order)

        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-2")
        self.executor.maker_order.order = self._in_flight_order(
            "OID-BUY-2", TradeType.BUY, Decimal("0"), Decimal("99"), OrderState.OPEN)

        self.executor.process_order_filled_event(1, MagicMock(), self._filled_event("OID-BUY-1", Decimal("40")))
        self.assertEqual(self.executor.status, RunnableStatus.SHUTTING_DOWN)
        self.assertEqual(self.strategy.sell.call_args.args[2], Decimal("40"))
        self.strategy.cancel.assert_called_once_with("binance", "ETH-USDT", "OID-BUY-2")

        # The executor does not terminate while the replacement is still open.
        await self.executor.control_task()
        self.assertEqual(self.executor.status, RunnableStatus.SHUTTING_DOWN)
        self.strategy.cancel.assert_called_once()

        # The replacement filled 10 before its cancel was confirmed: that is hedged too,
        # once the first hedge is done.
        self.executor.maker_order.order.executed_amount_base = Decimal("10")
        self.executor.maker_order.order.current_state = OrderState.CANCELED
        self.executor.process_order_canceled_event(
            1, MagicMock(), OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-2"))
        self.assertEqual(self.strategy.sell.call_count, 1)
        self.executor.taker_order.order = self._in_flight_order(
            "OID-SELL-1", TradeType.SELL, Decimal("40"), Decimal("101"), OrderState.FILLED)
        self.executor.process_order_completed_event(1, MagicMock(), SellOrderCompletedEvent(
            base_asset="ETH", quote_asset="USDT", base_asset_amount=Decimal("40"),
            quote_asset_amount=Decimal("4040"), order_type=OrderType.MARKET,
            timestamp=1234, order_id="OID-SELL-1"))
        self.assertEqual(self.strategy.sell.call_count, 2)
        self.assertEqual(self.strategy.sell.call_args.args[2], Decimal("10"))

        self.executor.taker_order.order = self._in_flight_order(
            "OID-SELL-2", TradeType.SELL, Decimal("10"), Decimal("101"), OrderState.FILLED)
        self.executor.process_order_completed_event(1, MagicMock(), SellOrderCompletedEvent(
            base_asset="ETH", quote_asset="USDT", base_asset_amount=Decimal("10"),
            quote_asset_amount=Decimal("1010"), order_type=OrderType.MARKET,
            timestamp=1234, order_id="OID-SELL-2"))
        await self.executor.control_task()
        self.assertEqual(self.executor.status, RunnableStatus.TERMINATED)

    async def test_shutdown_retries_an_unconfirmed_replacement_cancel(self):
        self.executor._status = RunnableStatus.SHUTTING_DOWN
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-2")
        self.executor.maker_order.order = self._in_flight_order(
            "OID-BUY-2", TradeType.BUY, Decimal("0"), Decimal("99"), OrderState.OPEN)
        for timestamp in (1000.0, 1030.0, 1065.0):
            self.strategy.current_timestamp = timestamp
            await self.executor.control_task()
        self.assertEqual(self.strategy.cancel.call_count, 2)
        self.assertEqual(self.executor.status, RunnableStatus.SHUTTING_DOWN)

    def test_pnl_and_fees_cover_every_maker_order_and_hedge(self):
        # A cancelled maker order that ends up filling 70 is hedged in orders of 40 and
        # 30. Both hedges must count towards PnL and fees.
        self.executor._status = RunnableStatus.RUNNING
        maker_order = TrackedOrder(order_id="OID-BUY-1")
        maker_order.order = self._in_flight_order(
            "OID-BUY-1", TradeType.BUY, Decimal("0"), Decimal("100"), OrderState.CANCELED)
        self.executor.maker_order = maker_order
        self.executor.process_order_canceled_event(
            1, MagicMock(), OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-1"))

        for hedge_id, late_fill in (("OID-SELL-1", Decimal("40")), ("OID-SELL-2", Decimal("30"))):
            maker_order.order.executed_amount_base += late_fill
            maker_order.order.executed_amount_quote += late_fill * Decimal("100")
            self.executor.process_order_filled_event(1, MagicMock(), self._filled_event("OID-BUY-1", late_fill))
            self.assertEqual(self.executor.taker_order.order_id, hedge_id)
            self.executor.taker_order.order = self._in_flight_order(
                hedge_id, TradeType.SELL, late_fill, Decimal("102"), OrderState.FILLED)
            self.executor.process_order_completed_event(1, MagicMock(), SellOrderCompletedEvent(
                base_asset="ETH", quote_asset="USDT", base_asset_amount=late_fill,
                quote_asset_amount=late_fill * Decimal("102"), order_type=OrderType.MARKET,
                timestamp=1234, order_id=hedge_id))

        self.executor._status = RunnableStatus.TERMINATED
        # Sold 70 at 102, bought 70 at 100, no fees on these orders.
        self.assertEqual(self.executor.get_net_pnl_quote(), Decimal("140"))
        self.assertEqual(self.executor.get_cum_fees_quote(), Decimal("0"))

    async def test_fill_below_the_taker_minimum_waits_for_more_fills(self):
        # A late fill of 0.5 is below the taker minimum order size of 1. It is not sent
        # (the exchange would reject it and the retries would run out) and is hedged
        # together with the next fill.
        self.executor._status = RunnableStatus.RUNNING
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        self.executor.process_order_canceled_event(
            1, MagicMock(), OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-1"))

        self.executor.process_order_filled_event(1, MagicMock(), self._filled_event("OID-BUY-1", Decimal("0.5")))
        self.strategy.sell.assert_not_called()
        self.assertEqual(self.executor._current_retries, 0)

        self.executor.process_order_filled_event(1, MagicMock(), self._filled_event("OID-BUY-1", Decimal("0.7")))
        self.assertEqual(self.strategy.sell.call_count, 1)
        self.assertEqual(self.strategy.sell.call_args.args[2], Decimal("1.2"))

    async def test_amount_rounded_off_a_hedge_is_carried_into_the_next_one(self):
        # The taker connector rounds amounts down to its step of 0.1. Fills of 1.05 and
        # 0.15 must be hedged as 1.0 and 0.2, not 1.0 and 0.1.
        kucoin = self.strategy.connectors["kucoin"]
        kucoin.trading_rules = {"ETH-USDT": TradingRule(
            trading_pair="ETH-USDT", min_order_size=Decimal("0.1"), min_notional_size=Decimal("10"))}
        kucoin.quantize_order_amount.side_effect = (
            lambda trading_pair, amount: (amount // Decimal("0.1")) * Decimal("0.1"))
        self.executor._status = RunnableStatus.RUNNING
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        self.executor.process_order_canceled_event(
            1, MagicMock(), OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-1"))

        self.executor.process_order_filled_event(1, MagicMock(), self._filled_event("OID-BUY-1", Decimal("1.05")))
        self.assertEqual(self.strategy.sell.call_args.args[2], Decimal("1.0"))
        self.executor.process_order_completed_event(1, MagicMock(), SellOrderCompletedEvent(
            base_asset="ETH", quote_asset="USDT", base_asset_amount=Decimal("1.0"),
            quote_asset_amount=Decimal("100"), order_type=OrderType.MARKET,
            timestamp=1234, order_id="OID-SELL-1"))
        # The 0.05 left over is below the step, so it waits for the next fill.
        self.assertEqual(self.strategy.sell.call_count, 1)

        self.executor.process_order_filled_event(1, MagicMock(), self._filled_event("OID-BUY-1", Decimal("0.15")))
        self.assertEqual(self.strategy.sell.call_count, 2)
        self.assertEqual(self.strategy.sell.call_args.args[2], Decimal("0.2"))

    async def test_shutdown_waits_for_the_completed_event_of_a_filled_replacement(self):
        # The replacement's fills reach its order amount before its completed event is
        # processed. The executor must not terminate in between: that would drop the
        # listener, and the replacement's 100 would never be hedged.
        self.strategy.current_timestamp = 1000.0
        self.executor._status = RunnableStatus.RUNNING
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        self.executor.process_order_canceled_event(
            1, MagicMock(), OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-1"))
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-2")
        self.executor.maker_order.order = self._in_flight_order(
            "OID-BUY-2", TradeType.BUY, Decimal("100"), Decimal("99"), OrderState.OPEN)

        self.executor.process_order_filled_event(1, MagicMock(), self._filled_event("OID-BUY-1", Decimal("40")))
        self.executor.taker_order.order = self._in_flight_order(
            "OID-SELL-1", TradeType.SELL, Decimal("40"), Decimal("101"), OrderState.FILLED)
        self.executor.process_order_completed_event(1, MagicMock(), SellOrderCompletedEvent(
            base_asset="ETH", quote_asset="USDT", base_asset_amount=Decimal("40"),
            quote_asset_amount=Decimal("4040"), order_type=OrderType.MARKET,
            timestamp=1234, order_id="OID-SELL-1"))

        await self.executor.control_task()
        self.assertEqual(self.executor.status, RunnableStatus.SHUTTING_DOWN)
        # A filled order has nothing left to cancel.
        self.strategy.cancel.assert_not_called()

        self.executor.process_order_completed_event(1, MagicMock(), BuyOrderCompletedEvent(
            base_asset="ETH", quote_asset="USDT", base_asset_amount=Decimal("100"),
            quote_asset_amount=Decimal("9900"), order_type=OrderType.LIMIT,
            timestamp=1234, order_id="OID-BUY-2"))
        self.assertEqual(self.strategy.sell.call_count, 2)
        self.assertEqual(self.strategy.sell.call_args.args[2], Decimal("100"))

    async def test_fill_below_the_taker_minimum_notional_is_not_sent(self):
        self.executor._status = RunnableStatus.RUNNING
        self.strategy.connectors["kucoin"].get_price.return_value = Decimal("5")
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        self.executor.process_order_canceled_event(
            1, MagicMock(), OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-1"))
        # 1.5 is above the minimum size of 1, but 1.5 * 5 is below the minimum notional of 10.
        self.executor.process_order_filled_event(1, MagicMock(), self._filled_event("OID-BUY-1", Decimal("1.5")))
        self.strategy.sell.assert_not_called()

        # With nothing else to wait for, the executor terminates and reports the remainder.
        await self.executor.control_task()
        self.assertEqual(self.executor.status, RunnableStatus.TERMINATED)
        self.assertTrue(self.is_logged("WARNING", "Maker fill of 1.5 is left unhedged: it is below the minimum "
                                                  "order on kucoin ETH-USDT."))

    async def test_taker_minimum_uses_the_price_of_the_connector_minimum_check(self):
        # The taker connector values a market order at get_price(trading_pair, False)
        # for its minimum notional check. A fill of 0.1 at 100 meets the minimum of 10
        # and must be hedged, even if the quote for the full order amount (99) is lower.
        kucoin = self.strategy.connectors["kucoin"]
        kucoin.trading_rules = {"ETH-USDT": TradingRule(
            trading_pair="ETH-USDT", min_order_size=Decimal("0.01"), min_notional_size=Decimal("10"))}
        kucoin.get_price.return_value = Decimal("100")
        self.executor._status = RunnableStatus.RUNNING
        self.executor._taker_result_price = Decimal("99")
        self.executor.maker_order = TrackedOrder(order_id="OID-BUY-1")
        self.executor.process_order_canceled_event(
            1, MagicMock(), OrderCancelledEvent(timestamp=1234, order_id="OID-BUY-1"))

        self.executor.process_order_filled_event(1, MagicMock(), self._filled_event("OID-BUY-1", Decimal("0.1")))
        kucoin.get_price.assert_called_with("ETH-USDT", False)
        self.assertEqual(self.strategy.sell.call_count, 1)
        self.assertEqual(self.strategy.sell.call_args.args[2], Decimal("0.1"))

    def test_get_custom_info(self):
        self.assertEqual(self.executor.get_custom_info(), {'maker_connector': 'binance',
                                                           'maker_target_price': Decimal('1'),
                                                           'maker_trading_pair': 'ETH-USDT',
                                                           'max_profitability': Decimal('0.02'),
                                                           'min_profitability': Decimal('0.01'),
                                                           'net_profitability': Decimal('-1'),
                                                           'order_amount': Decimal('100'),
                                                           'side': TradeType.BUY,
                                                           'taker_connector': 'kucoin',
                                                           'taker_price': Decimal('1'),
                                                           'taker_trading_pair': 'ETH-USDT',
                                                           'target_profitability_pct': Decimal('0.015'),
                                                           'trade_profitability': Decimal('0'),
                                                           'tx_cost': Decimal('1'),
                                                           'tx_cost_pct': Decimal('1')})

    def test_to_format_status(self):
        self.assertIn("Maker Side: TradeType.BUY", self.executor.to_format_status())

    def test_early_stop(self):
        self.executor._status = RunnableStatus.RUNNING
        self.executor.maker_order = Mock(spec=TrackedOrder)
        self.executor.maker_order.is_open = True
        self.executor.early_stop()
        self.assertEqual(self.executor._status, RunnableStatus.TERMINATED)

    def test_get_cum_fees_quote_not_executed(self):
        self.assertEqual(self.executor.get_cum_fees_quote(), Decimal('0'))

    @patch.object(XEMMExecutor, 'rate_oracle', create=True)
    async def test_get_quote_asset_conversion_rate_none(self, mock_rate_oracle):
        mock_rate_oracle.get_pair_rate.return_value = None
        self.executor.quote_conversion_pair = "USDC-USDT"
        with self.assertRaises(ValueError):
            await self.executor.get_quote_asset_conversion_rate()

    @patch.object(XEMMExecutor, 'rate_oracle', create=True)
    async def test_get_quote_asset_conversion_rate_exception(self, mock_rate_oracle):
        mock_rate_oracle.get_pair_rate.side_effect = Exception("Test exception")
        self.executor.quote_conversion_pair = "USDC-USDT"
        with self.assertRaises(Exception):
            await self.executor.get_quote_asset_conversion_rate()
