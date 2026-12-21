import asyncio
from decimal import Decimal
from unittest import TestCase
from unittest.mock import AsyncMock, MagicMock

from controllers.generic.xemm_multiple_levels import XEMMMultipleLevels, XEMMMultipleLevelsConfig
from hummingbot.core.data_type.common import TradeType
from hummingbot.data_feed.market_data_provider import MarketDataProvider


class TestXEMMMultipleLevelsRefill(TestCase):

    def setUp(self):
        config = XEMMMultipleLevelsConfig(
            id="test",
            maker_connector="mexc",
            maker_trading_pair="PEPE-USDT",
            taker_connector="binance",
            taker_trading_pair="PEPE-USDT",
            buy_levels_targets_amount="0.003,10-0.006,20-0.009,30",
            sell_levels_targets_amount="0.003,10-0.006,20-0.009,30",
            min_profitability=Decimal("0.002"),
            max_profitability=Decimal("0.01"),
            total_amount_quote=Decimal("100"),
        )
        market_data_provider = MagicMock(spec=MarketDataProvider)
        market_data_provider.get_price_by_type.return_value = Decimal("1")
        market_data_provider.time.return_value = 1000
        self.controller = XEMMMultipleLevels(
            config=config,
            market_data_provider=market_data_provider,
            actions_queue=AsyncMock(spec=asyncio.Queue),
        )
        self.controller.executors_info = []

    @staticmethod
    def _active_executor(maker_side: TradeType, target_profitability: str):
        executor = MagicMock()
        executor.is_done = False
        executor.filled_amount_quote = Decimal("0")
        executor.config.maker_side = maker_side
        executor.config.target_profitability = Decimal(target_profitability)
        return executor

    def _created_levels(self, actions, maker_side: TradeType):
        return sorted(a.executor_config.target_profitability for a in actions
                      if a.executor_config.maker_side == maker_side)

    def test_creates_all_levels_when_no_executors_are_active(self):
        actions = self.controller.determine_executor_actions()

        expected = [Decimal("0.003"), Decimal("0.006"), Decimal("0.009")]
        self.assertEqual(expected, self._created_levels(actions, TradeType.BUY))
        self.assertEqual(expected, self._created_levels(actions, TradeType.SELL))

    def test_refills_missing_buy_levels_while_another_buy_level_is_active(self):
        self.controller.executors_info = [self._active_executor(TradeType.BUY, "0.003")]

        actions = self.controller.determine_executor_actions()

        self.assertEqual([Decimal("0.006"), Decimal("0.009")], self._created_levels(actions, TradeType.BUY))
        self.assertEqual([Decimal("0.003"), Decimal("0.006"), Decimal("0.009")],
                         self._created_levels(actions, TradeType.SELL))

    def test_refills_missing_sell_levels_while_another_sell_level_is_active(self):
        self.controller.executors_info = [self._active_executor(TradeType.SELL, "0.009")]

        actions = self.controller.determine_executor_actions()

        self.assertEqual([Decimal("0.003"), Decimal("0.006")], self._created_levels(actions, TradeType.SELL))
        self.assertEqual([Decimal("0.003"), Decimal("0.006"), Decimal("0.009")],
                         self._created_levels(actions, TradeType.BUY))
