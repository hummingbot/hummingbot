from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from hummingbot.core.data_type.common import TradeType
from hummingbot.strategy.strategy_v2_base import StrategyV2Base
from scripts.v2_funding_rate_arb import FundingRateArbitrage, FundingRateArbitrageConfig


class TestV2FundingRateArb(TestCase):
    def setUp(self):
        self.strategy = object.__new__(FundingRateArbitrage)
        self.strategy.config = FundingRateArbitrageConfig(tokens={"ETH"})
        self.strategy.active_funding_arbitrages = {}
        self.strategy.stopped_funding_arbitrages = {"ETH": []}
        # Hyperliquid baseline 0.0000125/1h and Binance baseline 0.0001/8h
        # normalize to exactly the same per-second rate, so the spread is 0.
        self.zero_spread_report = {
            "hyperliquid_perpetual": SimpleNamespace(rate=Decimal("0.0000125"),
                                                   next_funding_utc_timestamp=3600),
            "binance_perpetual": SimpleNamespace(rate=Decimal("0.0001"),
                                                 next_funding_utc_timestamp=28800),
        }
        self.strategy.get_funding_info_by_token = MagicMock(return_value=self.zero_spread_report)

    def test_create_actions_proposal_skips_token_when_spread_is_zero(self):
        self.assertIsNone(self.strategy.get_most_profitable_combination(self.zero_spread_report))
        self.assertEqual([], self.strategy.create_actions_proposal())

    def test_format_status_does_not_crash_when_spread_is_zero(self):
        self.strategy.ready_to_trade = True
        self.strategy.current_timestamp = 0
        with patch.object(StrategyV2Base, "format_status", return_value="base status"):
            status = self.strategy.format_status()
        self.assertIn("ETH", status)

    def test_stop_actions_proposal_removes_stopped_token_from_active(self):
        executor = SimpleNamespace(id="executor-1", net_pnl_quote=Decimal("10"))
        self.strategy.active_funding_arbitrages = {
            "ETH": {
                "connector_1": "hyperliquid_perpetual",
                "connector_2": "binance_perpetual",
                "executors_ids": ["executor-1"],
                "side": TradeType.BUY,
                "funding_payments": [],
            }
        }
        self.strategy.get_all_executors = MagicMock(return_value=[executor])

        actions = self.strategy.stop_actions_proposal()

        self.assertEqual(1, len(actions))
        self.assertEqual("executor-1", actions[0].executor_id)
        self.assertNotIn("ETH", self.strategy.active_funding_arbitrages)
        self.assertEqual(1, len(self.strategy.stopped_funding_arbitrages["ETH"]))
        # A later tick must not re-emit stop actions for the same executors.
        self.assertEqual([], self.strategy.stop_actions_proposal())
        self.assertEqual(1, len(self.strategy.stopped_funding_arbitrages["ETH"]))
