import asyncio
from decimal import Decimal
from unittest import TestCase
from unittest.mock import AsyncMock, MagicMock

from controllers.generic.multi_grid_strike import GridConfig, MultiGridStrike, MultiGridStrikeConfig
from hummingbot.core.data_type.common import OrderType, TradeType
from hummingbot.data_feed.market_data_provider import MarketDataProvider
from hummingbot.strategy_v2.executors.grid_executor.data_types import GridExecutorConfig
from hummingbot.strategy_v2.executors.position_executor.data_types import TripleBarrierConfig
from hummingbot.strategy_v2.models.base import RunnableStatus
from hummingbot.strategy_v2.models.executor_actions import CreateExecutorAction
from hummingbot.strategy_v2.models.executors_info import ExecutorInfo


def _grid_config(grid_id: str, side: TradeType) -> GridConfig:
    return GridConfig(
        grid_id=grid_id,
        start_price=Decimal("54000"),
        end_price=Decimal("64000"),
        limit_price=Decimal("0"),
        side=side,
        amount_quote_pct=Decimal("0.5"),
    )


def _executor_info(executor_id: str, level_id: str, side: TradeType) -> ExecutorInfo:
    config = GridExecutorConfig(
        id=executor_id,
        timestamp=1_700_000_000.0,
        connector_name="binance_perpetual",
        trading_pair="BTC-USDC",
        start_price=Decimal("54000"),
        end_price=Decimal("64000"),
        limit_price=Decimal("0"),
        side=side,
        total_amount_quote=Decimal("882"),
        triple_barrier_config=TripleBarrierConfig(
            take_profit=Decimal("0.01"),
            open_order_type=OrderType.LIMIT_MAKER,
            take_profit_order_type=OrderType.LIMIT_MAKER,
        ),
        level_id=level_id,
    )
    return ExecutorInfo(
        id=executor_id,
        timestamp=1_700_000_000.0,
        type="grid_executor",
        status=RunnableStatus.RUNNING,
        config=config,
        net_pnl_pct=Decimal("0"),
        net_pnl_quote=Decimal("0"),
        cum_fees_quote=Decimal("0"),
        filled_amount_quote=Decimal("0"),
        is_active=True,
        is_trading=True,
        custom_info={},
    )


class TestMultiGridStrikeDuplicateGrids(TestCase):
    """Regression test: the backtest engine refreshes executors_info between candles
    but never calls update_processed_data, so determine_executor_actions must see the
    executors it already created without relying on that hook."""

    def _make_controller(self, mid_price: str = "59000") -> MultiGridStrike:
        config = MultiGridStrikeConfig(
            id="test",
            connector_name="binance_perpetual",
            trading_pair="BTC-USDC",
            total_amount_quote=Decimal("1764"),
            min_spread_between_orders=Decimal("0.001"),
            min_order_amount_quote=Decimal("50"),
            max_open_orders=15,
            max_orders_per_batch=15,
            order_frequency=0,
            grids=[_grid_config("buy", TradeType.BUY), _grid_config("sell", TradeType.SELL)],
        )
        market_data_provider = MagicMock(spec=MarketDataProvider)
        market_data_provider.get_price_by_type.return_value = Decimal(mid_price)
        market_data_provider.time.return_value = 1_700_000_000.0
        return MultiGridStrike(
            config=config,
            market_data_provider=market_data_provider,
            actions_queue=AsyncMock(spec=asyncio.Queue),
        )

    def test_running_executors_do_not_duplicate(self):
        controller = self._make_controller()
        controller.executors_info = [
            _executor_info("exec-buy", "buy", TradeType.BUY),
            _executor_info("exec-sell", "sell", TradeType.SELL),
        ]
        self.assertEqual(controller.determine_executor_actions(), [])

    def test_creates_one_executor_per_enabled_grid(self):
        controller = self._make_controller()
        controller.executors_info = []
        actions = controller.determine_executor_actions()
        self.assertEqual(len(actions), 2)
        self.assertTrue(all(isinstance(action, CreateExecutorAction) for action in actions))
        self.assertEqual(
            sorted(action.executor_config.level_id for action in actions), ["buy", "sell"]
        )

    def test_newly_created_executor_is_not_recreated_on_next_tick(self):
        controller = self._make_controller()
        controller.executors_info = []
        self.assertEqual(len(controller.determine_executor_actions()), 2)
        # The engine only hands the new executors back on the next candle.
        controller.executors_info = [
            _executor_info("exec-buy", "buy", TradeType.BUY),
            _executor_info("exec-sell", "sell", TradeType.SELL),
        ]
        self.assertEqual(controller.determine_executor_actions(), [])

    def test_price_outside_bounds_opens_nothing(self):
        controller = self._make_controller(mid_price="50000")
        controller.executors_info = []
        self.assertEqual(controller.determine_executor_actions(), [])

    def test_disabled_grid_is_skipped(self):
        controller = self._make_controller()
        controller.config.grids[1].enabled = False
        controller.executors_info = []
        actions = controller.determine_executor_actions()
        self.assertEqual([action.executor_config.level_id for action in actions], ["buy"])

    def test_stopped_executor_in_history_does_not_block_replacement(self):
        # The engine keeps a terminated executor in executors_info for an hour.
        # A map that only ever adds ids would still point at it, and
        # get_executor_by_grid_id() would return it without checking is_active.
        controller = self._make_controller()
        stopped = _executor_info("exec-buy", "buy", TradeType.BUY)
        stopped.is_active = False
        stopped.is_trading = False
        stopped.status = RunnableStatus.TERMINATED
        controller.executors_info = [
            stopped,
            _executor_info("exec-sell", "sell", TradeType.SELL),
        ]
        controller._grid_executor_mapping = {"buy": "exec-buy", "sell": "exec-sell"}
        actions = controller.determine_executor_actions()
        self.assertEqual([action.executor_config.level_id for action in actions], ["buy"])
        self.assertNotIn("exec-buy", controller._grid_executor_mapping.values())
