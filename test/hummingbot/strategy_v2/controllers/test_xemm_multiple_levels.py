import asyncio
from decimal import Decimal
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from unittest.mock import AsyncMock, MagicMock, patch

from controllers.generic.xemm_multiple_levels import XEMMMultipleLevels, XEMMMultipleLevelsConfig
from hummingbot.core.data_type.common import TradeType
from hummingbot.data_feed.market_data_provider import MarketDataProvider
from hummingbot.strategy_v2.executors.data_types import ConnectorPair
from hummingbot.strategy_v2.executors.xemm_executor.data_types import XEMMExecutorConfig
from hummingbot.strategy_v2.models.base import RunnableStatus
from hummingbot.strategy_v2.models.executors import CloseType
from hummingbot.strategy_v2.models.executors_info import ExecutorInfo


class TestXEMMMultipleLevelsBackoff(IsolatedAsyncioWrapperTestCase):

    TARGET = Decimal("0.0001")

    def setUp(self):
        super().setUp()
        self.market_data_provider = MagicMock(spec=MarketDataProvider)
        self.market_data_provider.time = MagicMock(return_value=1000.0)
        self.market_data_provider.get_price_by_type = MagicMock(return_value=Decimal("100"))
        self.actions_queue = AsyncMock(spec=asyncio.Queue)
        self.config = XEMMMultipleLevelsConfig(
            id="test-controller",
            controller_name="xemm_multiple_levels",
            maker_connector="hyperliquid",
            maker_trading_pair="USOL-USDC",
            taker_connector="binance",
            taker_trading_pair="SOL-USDT",
            buy_levels_targets_amount=[[self.TARGET, Decimal("12")]],
            sell_levels_targets_amount=[[self.TARGET, Decimal("12")]],
            min_profitability=Decimal("0.002"),
            max_profitability=Decimal("0.0005"),
            max_executors_imbalance=2,
            total_amount_quote=Decimal("48"),
        )
        with patch.object(XEMMMultipleLevels, "_initialize_gas_tokens"), \
                patch.object(XEMMMultipleLevels, "initialize_rate_sources"):
            self.controller = XEMMMultipleLevels(
                config=self.config,
                market_data_provider=self.market_data_provider,
                actions_queue=self.actions_queue,
            )

    def _executor_info(self, executor_id: str, side: TradeType = TradeType.BUY,
                       close_type: CloseType = None,
                       filled_amount_quote: Decimal = Decimal("0"),
                       cum_fees_quote: Decimal = Decimal("0")) -> ExecutorInfo:
        if side == TradeType.BUY:
            buying_market = ConnectorPair(connector_name="hyperliquid", trading_pair="USOL-USDC")
            selling_market = ConnectorPair(connector_name="binance", trading_pair="SOL-USDT")
        else:
            buying_market = ConnectorPair(connector_name="binance", trading_pair="SOL-USDT")
            selling_market = ConnectorPair(connector_name="hyperliquid", trading_pair="USOL-USDC")
        config = XEMMExecutorConfig(
            id=executor_id,
            controller_id="test-controller",
            timestamp=1000.0,
            buying_market=buying_market,
            selling_market=selling_market,
            maker_side=side,
            order_amount=Decimal("0.2"),
            min_profitability=self.TARGET - Decimal("0.002"),
            target_profitability=self.TARGET,
            max_profitability=self.TARGET + Decimal("0.0005"),
        )
        return ExecutorInfo(
            id=executor_id,
            timestamp=1000.0,
            type="xemm_executor",
            status=RunnableStatus.TERMINATED,
            config=config,
            net_pnl_pct=Decimal("0"),
            net_pnl_quote=Decimal("0"),
            cum_fees_quote=cum_fees_quote,
            filled_amount_quote=filled_amount_quote,
            is_active=False,
            is_trading=False,
            custom_info={},
            close_type=close_type,
            controller_id="test-controller",
        )

    def _buy_actions(self):
        return [action for action in self.controller.determine_executor_actions()
                if action.executor_config.maker_side == TradeType.BUY]

    async def test_backs_off_after_insufficient_balance(self):
        self.controller.executors_info = [
            self._executor_info("failed-1", close_type=CloseType.INSUFFICIENT_BALANCE)]

        self.market_data_provider.time.return_value = 1000.0
        self.assertEqual(self._buy_actions(), [])

        self.market_data_provider.time.return_value = 1004.0
        self.assertEqual(self._buy_actions(), [])

        self.market_data_provider.time.return_value = 1006.0
        self.assertEqual(len(self._buy_actions()), 1)

    async def test_successful_trade_resets_backoff(self):
        # A balance failure backs the level off.
        self.market_data_provider.time.return_value = 1000.0
        self.controller.executors_info = [
            self._executor_info("failed-1", close_type=CloseType.INSUFFICIENT_BALANCE)]
        self.assertEqual(self._buy_actions(), [])
        self.market_data_provider.time.return_value = 1001.0
        self.assertEqual(self._buy_actions(), [])

        # A completed trade on the same level paid fees, so balances changed and the
        # level may retry immediately instead of waiting out the backoff.
        self.market_data_provider.time.return_value = 1002.0
        self.controller.executors_info = [
            self._executor_info("traded-1", cum_fees_quote=Decimal("0.01"))]
        self.assertEqual(len(self._buy_actions()), 1)

    async def test_backs_off_after_rejected_maker_submission(self):
        # The exchange rejects the maker order and the executor closes FAILED with
        # no fill. That must back the level off like an insufficient-balance close.
        self.market_data_provider.time.return_value = 1000.0
        self.controller.executors_info = [
            self._executor_info("rejected-1", close_type=CloseType.FAILED)]
        self.assertEqual(self._buy_actions(), [])

        self.market_data_provider.time.return_value = 1004.0
        self.assertEqual(self._buy_actions(), [])

        self.market_data_provider.time.return_value = 1006.0
        self.assertEqual(len(self._buy_actions()), 1)

    async def test_failed_executor_with_fills_resets_instead_of_penalizing(self):
        self.market_data_provider.time.return_value = 1000.0
        self.controller.executors_info = [
            self._executor_info("rejected-1", close_type=CloseType.FAILED)]
        self.assertEqual(self._buy_actions(), [])

        # A failure after a real fill paid fees, so it must reset the backoff.
        self.market_data_provider.time.return_value = 1002.0
        self.controller.executors_info = [
            self._executor_info("failed-with-fill", close_type=CloseType.FAILED,
                                cum_fees_quote=Decimal("0.01"))]
        self.assertEqual(len(self._buy_actions()), 1)

    async def test_backoff_is_capped_and_the_level_keeps_retrying(self):
        # Repeated failures never switch the level off: the delay grows to the cap
        # and the level is tried again after it, however many failures came before.
        now = 1000.0
        for index in range(self.controller.LEVEL_BACKOFF_ERROR_AFTER + 3):
            self.market_data_provider.time.return_value = now
            self.controller.executors_info = [
                self._executor_info(f"failed-{index}", close_type=CloseType.FAILED)]
            self.assertEqual(self._buy_actions(), [])
            now += self.controller.LEVEL_BACKOFF_MAX + 1

        self.market_data_provider.time.return_value = now
        self.controller.executors_info = []
        self.assertEqual(len(self._buy_actions()), 1)

    async def test_backoff_delay_doubles_up_to_the_cap(self):
        delays = []
        now = 1000.0
        for index in range(6):
            self.market_data_provider.time.return_value = now
            self.controller.executors_info = [
                self._executor_info(f"failed-{index}", close_type=CloseType.INSUFFICIENT_BALANCE)]
            self._buy_actions()
            delays.append(self.controller._level_backoff_until[(TradeType.BUY, self.TARGET)] - now)
            now += 100
        self.assertEqual(delays, [5.0, 10.0, 20.0, 40.0, 60.0, 60.0])

    async def test_fill_on_the_other_side_resets_the_backoff(self):
        # The buy level ran out of quote balance. A sell fill brings quote balance
        # back, so the buy level may retry at once.
        self.market_data_provider.time.return_value = 1000.0
        self.controller.executors_info = [
            self._executor_info("buy-failed", close_type=CloseType.INSUFFICIENT_BALANCE)]
        self.assertEqual(self._buy_actions(), [])

        self.market_data_provider.time.return_value = 1001.0
        self.controller.executors_info = [
            self._executor_info("buy-failed", close_type=CloseType.INSUFFICIENT_BALANCE),
            self._executor_info("sell-traded", side=TradeType.SELL, cum_fees_quote=Decimal("0.01"))]
        self.assertEqual(len(self._buy_actions()), 1)

    async def test_an_old_trade_does_not_clear_a_newer_failure(self):
        # Completed executors stay in executors_info. A trade is applied once, so it
        # cannot clear a failure that happened after it.
        traded = self._executor_info("traded-1", cum_fees_quote=Decimal("0.01"))
        self.market_data_provider.time.return_value = 1000.0
        self.controller.executors_info = [traded]
        self._buy_actions()

        self.market_data_provider.time.return_value = 1010.0
        self.controller.executors_info = [
            traded, self._executor_info("failed-1", close_type=CloseType.INSUFFICIENT_BALANCE)]
        self.assertEqual(self._buy_actions(), [])
        self.market_data_provider.time.return_value = 1012.0
        self.assertEqual(self._buy_actions(), [])

    async def test_backoff_survives_thousands_of_failures_in_a_row(self):
        # An unfunded level can fail for days. The delay stays at the cap however
        # many failures came before.
        key = (TradeType.BUY, self.TARGET)
        self.controller._level_failures[key] = 5000
        self.market_data_provider.time.return_value = 1000.0
        self.controller.executors_info = [
            self._executor_info("failed-5001", close_type=CloseType.INSUFFICIENT_BALANCE)]
        self.assertEqual(self._buy_actions(), [])
        self.assertEqual(self.controller._level_backoff_until[key], 1000.0 + self.controller.LEVEL_BACKOFF_MAX)

    def _sell_actions(self):
        return [action for action in self.controller.determine_executor_actions()
                if action.executor_config.maker_side == TradeType.SELL]

    async def test_max_executors_imbalance_counts_completed_buy_without_filled_amount_quote(self):
        self.controller.config.max_executors_imbalance = 1
        self.controller.executors_info = [
            self._executor_info(
                "completed-buy-1",
                side=TradeType.BUY,
                close_type=CloseType.COMPLETED,
                filled_amount_quote=Decimal("0"),
                cum_fees_quote=Decimal("0.019992680"),
            )
        ]

        actions = self.controller.determine_executor_actions()
        buy_actions = [a for a in actions if a.executor_config.maker_side == TradeType.BUY]
        sell_actions = [a for a in actions if a.executor_config.maker_side == TradeType.SELL]
        self.assertEqual(buy_actions, [])
        self.assertEqual(len(sell_actions), 1)

    async def test_max_executors_imbalance_counts_completed_sell_without_filled_amount_quote(self):
        self.controller.config.max_executors_imbalance = 1
        self.controller.executors_info = [
            self._executor_info(
                "completed-sell-1",
                side=TradeType.SELL,
                close_type=CloseType.COMPLETED,
                filled_amount_quote=Decimal("0"),
                cum_fees_quote=Decimal("0.019992680"),
            )
        ]

        actions = self.controller.determine_executor_actions()
        buy_actions = [a for a in actions if a.executor_config.maker_side == TradeType.BUY]
        sell_actions = [a for a in actions if a.executor_config.maker_side == TradeType.SELL]
        self.assertEqual(len(buy_actions), 1)
        self.assertEqual(sell_actions, [])

    async def test_max_executors_imbalance_counts_zero_fee_completed_buy(self):
        # A zero-fee completed XEMM trade reports filled_amount_quote 0 and
        # cum_fees_quote 0. Once shutdown records CloseType.COMPLETED, it must
        # still count toward max_executors_imbalance.
        self.controller.config.max_executors_imbalance = 1
        self.controller.executors_info = [
            self._executor_info(
                "zero-fee-completed-buy-1",
                side=TradeType.BUY,
                close_type=CloseType.COMPLETED,
                filled_amount_quote=Decimal("0"),
                cum_fees_quote=Decimal("0"),
            )
        ]

        actions = self.controller.determine_executor_actions()
        buy_actions = [a for a in actions if a.executor_config.maker_side == TradeType.BUY]
        sell_actions = [a for a in actions if a.executor_config.maker_side == TradeType.SELL]
        self.assertEqual(buy_actions, [])
        self.assertEqual(len(sell_actions), 1)

    async def test_max_executors_imbalance_counts_zero_fee_completed_sell(self):
        self.controller.config.max_executors_imbalance = 1
        self.controller.executors_info = [
            self._executor_info(
                "zero-fee-completed-sell-1",
                side=TradeType.SELL,
                close_type=CloseType.COMPLETED,
                filled_amount_quote=Decimal("0"),
                cum_fees_quote=Decimal("0"),
            )
        ]

        actions = self.controller.determine_executor_actions()
        buy_actions = [a for a in actions if a.executor_config.maker_side == TradeType.BUY]
        sell_actions = [a for a in actions if a.executor_config.maker_side == TradeType.SELL]
        self.assertEqual(len(buy_actions), 1)
        self.assertEqual(sell_actions, [])

    async def test_max_executors_imbalance_ignores_unfilled_stopped_executors(self):
        self.controller.config.max_executors_imbalance = 1
        self.market_data_provider.time.return_value = 1000.0
        self.controller.executors_info = [
            self._executor_info("failed-buy-1", side=TradeType.BUY, close_type=CloseType.FAILED)
        ]
        self.assertEqual(self._buy_actions(), [])

        # Once the failure backoff expires, the unfilled stopped buy must not block
        # creating a new buy executor via max_executors_imbalance.
        self.market_data_provider.time.return_value = 1006.0
        self.assertEqual(len(self._buy_actions()), 1)
