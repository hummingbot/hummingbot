from decimal import Decimal
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from unittest.mock import AsyncMock, MagicMock, patch

from hummingbot.connector.test_support.mock_paper_exchange import MockPaperExchange
from hummingbot.core.data_type.common import TradeType
from hummingbot.core.data_type.funding_info import FundingInfo, FundingInfoUpdate
from scripts.v2_funding_rate_arb import FundingRateArbitrage, FundingRateArbitrageConfig


class TestFundingRateArbitrage(IsolatedAsyncioWrapperTestCase):
    def setUp(self):
        self.config = FundingRateArbitrageConfig(connectors="bitget_perpetual,binance_perpetual", tokens="WIF")
        connectors = {connector_name: MockPaperExchange() for connector_name in self.config.connectors}
        with patch('asyncio.create_task', return_value=MagicMock()):
            with patch(
                'hummingbot.strategy.strategy_v2_base.StrategyV2Base.listen_to_executor_actions',
                return_value=AsyncMock(),
            ):
                with patch('hummingbot.strategy.strategy_v2_base.ExecutorOrchestrator'):
                    with patch('hummingbot.strategy.strategy_v2_base.MarketDataProvider'):
                        self.strategy = FundingRateArbitrage(connectors, self.config)

    @staticmethod
    def _funding_info(rate: str, funding_interval_hours=None) -> FundingInfo:
        return FundingInfo(
            trading_pair="WIF-USDT",
            index_price=Decimal("1"),
            mark_price=Decimal("1"),
            next_funding_utc_timestamp=1700000000,
            rate=Decimal(rate),
            funding_interval_hours=funding_interval_hours,
        )

    def test_normalized_funding_rate_uses_the_interval_reported_by_the_exchange(self):
        for hours in (1, 4, 8):
            with self.subTest(hours=hours):
                report = {"bitget_perpetual": self._funding_info("0.0036", funding_interval_hours=hours)}

                rate = self.strategy.get_normalized_funding_rate_in_seconds(report, "bitget_perpetual")

                self.assertEqual(Decimal("0.0036") / (hours * 60 * 60), rate)

    def test_normalized_funding_rate_prefers_the_reported_interval_over_the_static_map(self):
        # the static map says hyperliquid pays every hour; a reported interval wins over it
        report = {"hyperliquid_perpetual": self._funding_info("0.0036", funding_interval_hours=4)}

        rate = self.strategy.get_normalized_funding_rate_in_seconds(report, "hyperliquid_perpetual")

        self.assertEqual(Decimal("0.0036") / (4 * 60 * 60), rate)

    def test_normalized_funding_rate_falls_back_to_the_static_map_when_no_interval_is_reported(self):
        report = {
            "hyperliquid_perpetual": self._funding_info("0.0036"),
            "binance_perpetual": self._funding_info("0.0036"),
            "bitget_perpetual": self._funding_info("0.0036"),
        }

        self.assertEqual(
            Decimal("0.0036") / (1 * 60 * 60),
            self.strategy.get_normalized_funding_rate_in_seconds(report, "hyperliquid_perpetual"))
        self.assertEqual(
            Decimal("0.0036") / (8 * 60 * 60),
            self.strategy.get_normalized_funding_rate_in_seconds(report, "binance_perpetual"))
        # a connector that is not in the map keeps the 8 hour default
        self.assertEqual(
            Decimal("0.0036") / (8 * 60 * 60),
            self.strategy.get_normalized_funding_rate_in_seconds(report, "bitget_perpetual"))

    def test_normalized_funding_rate_follows_an_interval_update(self):
        funding_info = self._funding_info("0.0036", funding_interval_hours=8)
        report = {"bitget_perpetual": funding_info}

        funding_info.update(FundingInfoUpdate(trading_pair="WIF-USDT", funding_interval_hours=1))

        self.assertEqual(
            Decimal("0.0036") / (1 * 60 * 60),
            self.strategy.get_normalized_funding_rate_in_seconds(report, "bitget_perpetual"))

    def test_most_profitable_combination_compares_rates_over_the_same_period(self):
        # The same 0.01% per payment is eight times more per day when paid hourly: an 8 hour assumption for
        # both would see no difference at all.
        report = {
            "bitget_perpetual": self._funding_info("0.0001", funding_interval_hours=1),
            "binance_perpetual": self._funding_info("0.0001", funding_interval_hours=8),
        }

        connector_1, connector_2, side, daily_rate_difference = self.strategy.get_most_profitable_combination(report)

        self.assertEqual(Decimal("0.0001") * 24 - Decimal("0.0001") * 3, daily_rate_difference)
        # long where funding is cheaper to hold, short where it pays more
        expected_side = TradeType.SELL if connector_1 == "bitget_perpetual" else TradeType.BUY
        self.assertEqual(expected_side, side)
        self.assertEqual({"bitget_perpetual", "binance_perpetual"}, {connector_1, connector_2})
