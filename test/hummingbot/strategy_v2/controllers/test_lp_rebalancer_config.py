from decimal import Decimal
from unittest import TestCase
from unittest.mock import MagicMock

from pydantic import ValidationError

from controllers.generic.lp_rebalancer.lp_rebalancer import LPRebalancer, LPRebalancerConfig
from hummingbot.cli.strategy_configs import controller_updatable_fields
from hummingbot.core.data_type.common import TradeType


class TestLPRebalancerConfig(TestCase):

    def test_position_refresh_interval_is_not_live_updatable(self):
        self.assertNotIn("position_refresh_interval", controller_updatable_fields(LPRebalancerConfig))

    def test_rebalance_threshold_pct_bounds(self):
        base_kwargs = {
            "id": "lp_test",
            "connector_name": "meteora/clmm",
            "trading_pair": "SOL-USDC",
            "pool_address": "pool123",
            "total_amount_quote": Decimal("100"),
        }
        with self.assertRaises(ValidationError):
            LPRebalancerConfig(**base_kwargs, rebalance_threshold_pct=Decimal("100"))
        with self.assertRaises(ValidationError):
            LPRebalancerConfig(**base_kwargs, rebalance_threshold_pct=Decimal("-1"))
        cfg = LPRebalancerConfig(**base_kwargs, rebalance_threshold_pct=Decimal("0"))
        self.assertEqual(cfg.rebalance_threshold_pct, Decimal("0"))

    def test_calculate_amounts_uses_clamped_bounds_and_correct_out_of_range_sides(self):
        ctrl = LPRebalancer.__new__(LPRebalancer)
        ctrl.config = MagicMock(
            total_amount_quote=Decimal("100"),
            position_offset_pct=Decimal("-20"),
            position_width_pct=Decimal("10"),
        )
        # BUY with range [108, 120] strictly above spot (100) -> 100% base
        base_amt, quote_amt = ctrl._calculate_amounts(
            TradeType.BUY, Decimal("100"), lower_price=Decimal("108"), upper_price=Decimal("120")
        )
        self.assertEqual(base_amt, Decimal("1"))
        self.assertEqual(quote_amt, Decimal("0"))

        # SELL with range [80, 88] strictly below spot (100) -> 100% quote
        base_amt, quote_amt = ctrl._calculate_amounts(
            TradeType.SELL, Decimal("100"), lower_price=Decimal("80"), upper_price=Decimal("88")
        )
        self.assertEqual(base_amt, Decimal("0"))
        self.assertEqual(quote_amt, Decimal("100"))

        # Clamped bounds passed explicitly override unclamped _calculate_price_bounds
        base_amt, quote_amt = ctrl._calculate_amounts(
            TradeType.BUY, Decimal("100"), lower_price=Decimal("95"), upper_price=Decimal("105")
        )
        self.assertEqual(quote_amt, Decimal("50"))
        self.assertEqual(base_amt, Decimal("0.5"))
