import asyncio
import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

from controllers.generic.arbitrage_controller import ArbitrageController, ArbitrageControllerConfig
from hummingbot.data_feed.market_data_provider import MarketDataProvider
from hummingbot.strategy_v2.executors.arbitrage_executor.data_types import ArbitrageExecutorConfig
from hummingbot.strategy_v2.executors.data_types import ConnectorPair
from hummingbot.strategy_v2.models.base import RunnableStatus
from hummingbot.strategy_v2.models.executors import CloseType
from hummingbot.strategy_v2.models.executors_info import ExecutorInfo


class TestArbitrageController(unittest.TestCase):
    def setUp(self):
        self.pair_1 = ConnectorPair(connector_name="binance", trading_pair="SOL-USDT")
        self.pair_2 = ConnectorPair(connector_name="okx", trading_pair="SOL-USDC")
        self.config = ArbitrageControllerConfig(
            id="arb_ctrl_test",
            exchange_pair_1=self.pair_1,
            exchange_pair_2=self.pair_2,
            total_amount_quote=Decimal("100"),
            min_profitability=Decimal("0.01"),
            delay_between_executors=10,
            max_executors_imbalance=1,
            rate_connector="binance",
            quote_conversion_asset="USDT",
        )
        self.market_data_provider = MagicMock(spec=MarketDataProvider)
        self.market_data_provider.time.return_value = 1000.0
        self.market_data_provider.get_rate.return_value = Decimal("100")
        self.market_data_provider.quantize_order_amount.return_value = Decimal("1")
        self.actions_queue = AsyncMock(spec=asyncio.Queue)

        with patch.object(ArbitrageController, "_initialize_gas_tokens"):
            self.controller = ArbitrageController(
                config=self.config,
                market_data_provider=self.market_data_provider,
                actions_queue=self.actions_queue,
            )

    def _make_executor_info(
        self,
        buying_market: ConnectorPair,
        selling_market: ConnectorPair,
        status: RunnableStatus,
        close_type: CloseType = None,
        close_timestamp: float = 900.0,
    ) -> MagicMock:
        exec_cfg = ArbitrageExecutorConfig(
            timestamp=800.0,
            buying_market=buying_market,
            selling_market=selling_market,
            order_amount=Decimal("1"),
            min_profitability=Decimal("0.01"),
        )
        info = MagicMock(spec=ExecutorInfo)
        info.config = exec_cfg
        info.status = status
        info.close_type = close_type
        info.close_timestamp = close_timestamp
        return info

    def test_spawns_both_directions_when_balanced(self):
        self.controller.executors_info = []
        actions = self.controller.determine_executor_actions()
        self.assertEqual(len(actions), 2)
        buying_markets = {a.executor_config.buying_market for a in actions}
        self.assertEqual(buying_markets, {self.pair_1, self.pair_2})

    def test_positive_imbalance_blocks_buy_but_allows_rebalancing_sell(self):
        self.controller.executors_info = [
            self._make_executor_info(
                self.pair_1,
                self.pair_2,
                status=RunnableStatus.TERMINATED,
                close_type=CloseType.COMPLETED,
                close_timestamp=900.0,
            )
        ]
        actions = self.controller.determine_executor_actions()
        self.assertEqual(self.controller._imbalance, 1)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].executor_config.buying_market, self.pair_2)
        self.assertEqual(actions[0].executor_config.selling_market, self.pair_1)

    def test_negative_imbalance_blocks_sell_but_allows_rebalancing_buy(self):
        self.controller.executors_info = [
            self._make_executor_info(
                self.pair_2,
                self.pair_1,
                status=RunnableStatus.TERMINATED,
                close_type=CloseType.COMPLETED,
                close_timestamp=900.0,
            )
        ]
        actions = self.controller.determine_executor_actions()
        self.assertEqual(self.controller._imbalance, -1)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].executor_config.buying_market, self.pair_1)
        self.assertEqual(actions[0].executor_config.selling_market, self.pair_2)

    def test_non_completed_terminated_executors_do_not_skew_imbalance(self):
        self.controller.executors_info = [
            self._make_executor_info(
                self.pair_1,
                self.pair_2,
                status=RunnableStatus.TERMINATED,
                close_type=CloseType.FAILED,
                close_timestamp=900.0,
            ),
            self._make_executor_info(
                self.pair_1,
                self.pair_2,
                status=RunnableStatus.TERMINATED,
                close_type=CloseType.EARLY_STOP,
                close_timestamp=910.0,
            ),
        ]
        actions = self.controller.determine_executor_actions()
        self.assertEqual(self.controller._imbalance, 0)
        self.assertEqual(len(actions), 2)

    def test_delay_between_executors_enforced_after_completed_close(self):
        self.controller.executors_info = [
            self._make_executor_info(
                self.pair_1,
                self.pair_2,
                status=RunnableStatus.TERMINATED,
                close_type=CloseType.COMPLETED,
                close_timestamp=995.0,
            )
        ]
        self.market_data_provider.time.return_value = 1000.0
        actions = self.controller.determine_executor_actions()
        self.assertEqual(actions, [])

    def test_delay_between_executors_enforced_after_failed_close(self):
        self.controller.executors_info = [
            self._make_executor_info(
                self.pair_1,
                self.pair_2,
                status=RunnableStatus.TERMINATED,
                close_type=CloseType.FAILED,
                close_timestamp=995.0,
            )
        ]
        self.market_data_provider.time.return_value = 1000.0
        actions = self.controller.determine_executor_actions()
        self.assertEqual(self.controller._imbalance, 0)
        self.assertEqual(actions, [])

    def test_imbalance_below_higher_threshold_allows_both_directions(self):
        self.controller.config.max_executors_imbalance = 2
        self.controller.executors_info = [
            self._make_executor_info(
                self.pair_1,
                self.pair_2,
                status=RunnableStatus.TERMINATED,
                close_type=CloseType.COMPLETED,
                close_timestamp=900.0,
            )
        ]
        actions = self.controller.determine_executor_actions()
        self.assertEqual(self.controller._imbalance, 1)
        self.assertEqual(len(actions), 2)

        self.controller.executors_info.append(
            self._make_executor_info(
                self.pair_1,
                self.pair_2,
                status=RunnableStatus.TERMINATED,
                close_type=CloseType.COMPLETED,
                close_timestamp=950.0,
            )
        )
        actions = self.controller.determine_executor_actions()
        self.assertEqual(self.controller._imbalance, 2)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].executor_config.buying_market, self.pair_2)
        self.assertEqual(actions[0].executor_config.selling_market, self.pair_1)

    def test_active_buy_executor_prevents_duplicate_buy_while_allowing_sell(self):
        self.controller.executors_info = [
            self._make_executor_info(
                self.pair_1,
                self.pair_2,
                status=RunnableStatus.RUNNING,
                close_type=None,
                close_timestamp=0.0,
            )
        ]
        actions = self.controller.determine_executor_actions()
        self.assertEqual(self.controller._imbalance, 0)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].executor_config.buying_market, self.pair_2)
        self.assertEqual(actions[0].executor_config.selling_market, self.pair_1)
