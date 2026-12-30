import asyncio
from decimal import Decimal
from unittest import TestCase
from unittest.mock import AsyncMock, MagicMock

from controllers.generic.pmm_mister import PMMister, PMMisterConfig
from hummingbot.core.data_type.common import TradeType
from hummingbot.data_feed.market_data_provider import MarketDataProvider
from hummingbot.strategy_v2.executors.data_types import PositionSummary


class TestPMMisterPositionState(TestCase):

    def _make_controller(self, **config_overrides) -> PMMister:
        config_kwargs = dict(
            id="test",
            connector_name="binance",
            trading_pair="BTC-USDT",
            total_amount_quote=Decimal("1000"),
        )
        config_kwargs.update(config_overrides)
        config = PMMisterConfig(**config_kwargs)
        controller = PMMister(
            config=config,
            market_data_provider=MagicMock(spec=MarketDataProvider),
            actions_queue=AsyncMock(spec=asyncio.Queue),
        )
        controller.executors_info = []
        controller.positions_held = []
        controller.processed_data = {"reference_price": Decimal("100")}
        return controller

    def _make_position(self, amount: Decimal = Decimal("0.5")) -> PositionSummary:
        return PositionSummary(
            connector_name="binance",
            trading_pair="BTC-USDT",
            volume_traded_quote=Decimal("50"),
            side=TradeType.BUY,
            amount=amount,
            breakeven_price=Decimal("100"),
            unrealized_pnl_quote=Decimal("0"),
            realized_pnl_quote=Decimal("0"),
            cum_fees_quote=Decimal("0"),
        )

    def test_update_position_state_with_zero_target_base_pct(self):
        controller = self._make_controller(
            target_base_pct=Decimal("0"),
            min_base_pct=Decimal("0"),
            max_base_pct=Decimal("0.2"),
        )
        controller.positions_held = [self._make_position()]

        controller._update_position_state()

        self.assertEqual(Decimal("0"), controller.processed_data["deviation"])
        self.assertEqual(Decimal("0.05"), controller.processed_data["current_base_pct"])
        self.assertEqual(Decimal("0.5"), controller.processed_data["position_amount"])

    def test_update_position_state_deviation_from_target(self):
        controller = self._make_controller(target_base_pct=Decimal("0.5"))
        controller.positions_held = [self._make_position()]

        controller._update_position_state()

        # target is 500 quote, position is 50 quote -> 90% of the target is still missing
        self.assertEqual(Decimal("0.9"), controller.processed_data["deviation"])
        self.assertEqual(Decimal("0.05"), controller.processed_data["current_base_pct"])
