from decimal import Decimal
from test.isolated_asyncio_wrapper_test_case import IsolatedAsyncioWrapperTestCase
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, MagicMock, patch

from hummingbot.connector.test_support.mock_paper_exchange import MockPaperExchange
from hummingbot.core.data_type.common import TradeType
from hummingbot.core.data_type.funding_info import FundingInfo, FundingInfoUpdate
from hummingbot.strategy.strategy_v2_base import StrategyV2Base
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


class TestV2FundingRateArb(TestCase):
    def setUp(self):
        self.strategy = FundingRateArbitrage.__new__(FundingRateArbitrage)
        self.strategy.config = FundingRateArbitrageConfig(tokens={"ETH"})
        self.strategy.active_funding_arbitrages = {}
        self.strategy.stopping_funding_arbitrages = set()
        self.strategy.stopped_funding_arbitrages = {"ETH": []}
        # Hyperliquid baseline 0.0000125/1h and Binance baseline 0.0001/8h
        # normalize to exactly the same per-second rate, so the spread is 0.
        self.zero_spread_report = {
            "hyperliquid_perpetual": SimpleNamespace(rate=Decimal("0.0000125"),
                                                     next_funding_utc_timestamp=3600, funding_interval_hours=None),
            "binance_perpetual": SimpleNamespace(rate=Decimal("0.0001"),
                                                 next_funding_utc_timestamp=28800, funding_interval_hours=None),
        }
        self.strategy.get_funding_info_by_token = MagicMock(return_value=self.zero_spread_report)

    def test_create_actions_proposal_skips_token_when_spread_is_zero(self):
        self.assertIsNone(self.strategy.get_most_profitable_combination(self.zero_spread_report))
        self.assertEqual([], self.strategy.create_actions_proposal())

    def test_format_status_does_not_crash_when_spread_is_zero(self):
        self.strategy.ready_to_trade = True
        with patch.object(StrategyV2Base, "format_status", return_value="base status"):
            status = self.strategy.format_status()
        self.assertIn("ETH", status)

    def _start_take_profit_arbitrage(self):
        executors = [
            SimpleNamespace(id="executor-1", net_pnl_quote=Decimal("10"), is_active=True),
            SimpleNamespace(id="executor-2", net_pnl_quote=Decimal("10"), is_active=True),
        ]
        self.strategy.active_funding_arbitrages = {
            "ETH": {
                "connector_1": "hyperliquid_perpetual",
                "connector_2": "binance_perpetual",
                "executors_ids": ["executor-1", "executor-2"],
                "side": TradeType.BUY,
                "funding_payments": [],
            }
        }
        self.strategy.get_all_executors = MagicMock(return_value=executors)
        return executors

    def _make_entry_attractive(self):
        # A funding spread above the entry threshold, as can still be the case
        # right after a take profit.
        self.strategy.get_most_profitable_combination = MagicMock(
            return_value=("hyperliquid_perpetual", "binance_perpetual", TradeType.BUY, Decimal("1")))
        self.strategy.get_current_profitability_after_fees = MagicMock(return_value=Decimal("0"))
        self.strategy.get_position_executors_config = MagicMock(
            return_value=(SimpleNamespace(id="executor-3"), SimpleNamespace(id="executor-4")))

    def test_stop_actions_proposal_sends_stop_actions_only_once(self):
        self._start_take_profit_arbitrage()

        actions = self.strategy.stop_actions_proposal()

        self.assertEqual(["executor-1", "executor-2"], [action.executor_id for action in actions])
        self.assertEqual(1, len(self.strategy.stopped_funding_arbitrages["ETH"]))
        # Later ticks, with the executors still closing, must not re-emit stop
        # actions or record the arbitrage as stopped again.
        self.assertEqual([], self.strategy.stop_actions_proposal())
        self.assertEqual([], self.strategy.stop_actions_proposal())
        self.assertEqual(1, len(self.strategy.stopped_funding_arbitrages["ETH"]))

    def test_no_new_entry_while_stopped_executors_are_still_active(self):
        self._start_take_profit_arbitrage()
        self._make_entry_attractive()

        self.assertEqual(2, len(self.strategy.stop_actions_proposal()))

        # early_stop only flags the executors: they stay active until their
        # closing orders complete, and the token must stay blocked meanwhile.
        with patch("scripts.v2_funding_rate_arb.CreateExecutorAction") as create_action_mock:
            self.assertEqual([], self.strategy.create_actions_proposal())
            self.assertEqual([], self.strategy.stop_actions_proposal())
            self.assertEqual([], self.strategy.create_actions_proposal())
        create_action_mock.assert_not_called()
        self.assertIn("ETH", self.strategy.active_funding_arbitrages)

    def test_token_is_released_once_stopped_executors_are_done(self):
        executors = self._start_take_profit_arbitrage()
        self._make_entry_attractive()

        self.assertEqual(2, len(self.strategy.stop_actions_proposal()))
        executors[0].is_active = False
        self.assertEqual([], self.strategy.stop_actions_proposal())
        self.assertIn("ETH", self.strategy.active_funding_arbitrages)

        executors[1].is_active = False
        self.assertEqual([], self.strategy.stop_actions_proposal())
        self.assertNotIn("ETH", self.strategy.active_funding_arbitrages)
        self.assertEqual(1, len(self.strategy.stopped_funding_arbitrages["ETH"]))

        with patch("scripts.v2_funding_rate_arb.CreateExecutorAction") as create_action_mock:
            self.assertEqual(2, len(self.strategy.create_actions_proposal()))
        self.assertEqual(2, create_action_mock.call_count)
        self.assertEqual(["executor-3", "executor-4"],
                         self.strategy.active_funding_arbitrages["ETH"]["executors_ids"])
        # The new arbitrage is not treated as stopping: with the executors not
        # yet reported it is evaluated, not released.
        self.strategy.get_all_executors = MagicMock(return_value=[])
        self.strategy.stop_actions_proposal()
        self.assertIn("ETH", self.strategy.active_funding_arbitrages)
