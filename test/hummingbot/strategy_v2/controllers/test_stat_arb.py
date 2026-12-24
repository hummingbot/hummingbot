import asyncio
import math
import warnings
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock

import pandas as pd

from controllers.generic.stat_arb import StatArb, StatArbConfig
from hummingbot.strategy_v2.executors.data_types import ConnectorPair


class TestStatArbController(TestCase):
    def test_stat_arb_config_can_be_constructed(self):
        config = StatArbConfig.model_construct()

        self.assertEqual(config.controller_name, "stat_arb")

    def test_format_status_handles_unpopulated_processed_data(self):
        controller = StatArb.__new__(StatArb)
        controller.config = SimpleNamespace(
            connector_pair_dominant="dominant",
            connector_pair_hedge="hedge",
            interval="1m",
            lookback_period=300,
            entry_threshold=Decimal("2.0"),
            pos_hedge_ratio=Decimal("1.0"),
        )
        controller.theoretical_dominant_quote = Decimal("50")
        controller.theoretical_hedge_quote = Decimal("50")
        controller.processed_data = {}

        status = controller.to_format_status()

        self.assertEqual(1, len(status))
        self.assertIn("Position Dominant            : 0.00", status[0])
        self.assertIn("Signal: 0.00", status[0])

    def test_update_processed_data_stays_idle_when_spread_is_unavailable(self):
        controller = StatArb.__new__(StatArb)
        controller.processed_data = {"signal": 1}
        controller.get_spread_and_z_score = lambda: None

        asyncio.run(controller.update_processed_data())

        self.assertEqual(0, controller.processed_data["signal"])


class TestStatArbRegression(TestCase):
    DOMINANT = ConnectorPair(connector_name="binance_perpetual", trading_pair="SOL-USDT")
    HEDGE = ConnectorPair(connector_name="binance_perpetual", trading_pair="POPCAT-USDT")

    def controller_with_closes(self, dominant_closes, hedge_closes, lookback_period=None):
        closes = {
            self.DOMINANT.trading_pair: dominant_closes,
            self.HEDGE.trading_pair: hedge_closes,
        }
        controller = StatArb.__new__(StatArb)
        controller.config = SimpleNamespace(
            connector_pair_dominant=self.DOMINANT,
            connector_pair_hedge=self.HEDGE,
            interval="1m",
            lookback_period=lookback_period or len(dominant_closes),
        )
        controller.max_records = len(dominant_closes)
        controller.processed_data = {}
        controller.market_data_provider = MagicMock()
        controller.market_data_provider.get_candles_df.side_effect = (
            lambda connector_name, trading_pair, interval, max_records: pd.DataFrame({"close": closes[trading_pair]})
        )
        return controller

    @staticmethod
    def expected_fit(dominant_closes, hedge_closes):
        """
        Closed-form ordinary least squares of the hedge series on the dominant series, both expressed as price
        relative to the second candle (the first candle is consumed by the percentage change).
        """
        x = [price / dominant_closes[1] for price in dominant_closes[1:]]
        y = [price / hedge_closes[1] for price in hedge_closes[1:]]
        n = len(x)
        mean_x = sum(x) / n
        mean_y = sum(y) / n
        beta = sum((xi - mean_x) * (yi - mean_y) for xi, yi in zip(x, y)) / sum((xi - mean_x) ** 2 for xi in x)
        alpha = mean_y - beta * mean_x
        spreads = [(yi - (alpha + beta * xi)) / (alpha + beta * xi) * 100 for xi, yi in zip(x, y)]
        mean_spread = sum(spreads) / n
        std_spread = math.sqrt(sum((spread - mean_spread) ** 2 for spread in spreads) / n)
        return alpha, beta, spreads[-1], (spreads[-1] - mean_spread) / std_spread

    def test_regression_recovers_known_intercept_and_slope(self):
        # Relative to the second candle the dominant series is 1.0, 1.1, 1.2, 1.3 and the hedge series is
        # 1.0, 1.075, 1.15, 1.225, i.e. exactly hedge = 0.25 + 0.75 * dominant.
        controller = self.controller_with_closes(
            dominant_closes=[90.0, 100.0, 110.0, 120.0, 130.0],
            hedge_closes=[190.0, 200.0, 215.0, 230.0, 245.0],
        )

        controller.get_spread_and_z_score()

        self.assertAlmostEqual(0.25, controller.processed_data["alpha"], places=9)
        self.assertAlmostEqual(0.75, controller.processed_data["beta"], places=9)

    def test_spread_and_z_score_match_closed_form_least_squares(self):
        dominant_closes = [100.0, 101.0, 103.0, 102.0, 105.0, 107.0, 106.0, 110.0]
        hedge_closes = [50.0, 50.5, 51.0, 51.8, 52.0, 53.5, 53.0, 54.0]
        controller = self.controller_with_closes(dominant_closes, hedge_closes)

        spread, z_score = controller.get_spread_and_z_score()

        alpha, beta, expected_spread, expected_z_score = self.expected_fit(dominant_closes, hedge_closes)
        self.assertAlmostEqual(alpha, controller.processed_data["alpha"], places=9)
        self.assertAlmostEqual(beta, controller.processed_data["beta"], places=9)
        self.assertAlmostEqual(expected_spread, spread, places=9)
        self.assertAlmostEqual(expected_z_score, z_score, places=9)
        # The same results as literals, so a change in the calculation shows up as a changed number.
        self.assertAlmostEqual(0.228434106, controller.processed_data["alpha"], places=9)
        self.assertAlmostEqual(0.776699029, controller.processed_data["beta"], places=9)
        self.assertAlmostEqual(-0.468845066, spread, places=9)
        self.assertAlmostEqual(-0.586847340, z_score, places=9)

    def test_only_the_lookback_window_is_fitted(self):
        dominant_closes = [100.0, 101.0, 103.0, 102.0, 105.0, 107.0, 106.0, 110.0]
        hedge_closes = [50.0, 50.5, 51.0, 51.8, 52.0, 53.5, 53.0, 54.0]
        controller = self.controller_with_closes(
            [1.0, 500.0] + dominant_closes, [900.0, 3.0] + hedge_closes, lookback_period=len(dominant_closes))

        spread, z_score = controller.get_spread_and_z_score()

        alpha, beta, expected_spread, expected_z_score = self.expected_fit(dominant_closes, hedge_closes)
        self.assertAlmostEqual(alpha, controller.processed_data["alpha"], places=9)
        self.assertAlmostEqual(beta, controller.processed_data["beta"], places=9)
        self.assertAlmostEqual(expected_spread, spread, places=9)
        self.assertAlmostEqual(expected_z_score, z_score, places=9)

    def test_flat_dominant_series_measures_the_hedge_against_its_own_mean(self):
        # With a constant dominant price the slope and intercept cannot be told apart; only their sum (the
        # prediction at the single dominant value, 1.0) is determined, and it is the mean of the hedge series.
        hedge_closes = [50.0, 50.0, 51.0, 49.0, 52.0, 53.0]
        controller = self.controller_with_closes([100.0] * len(hedge_closes), hedge_closes)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            spread, z_score = controller.get_spread_and_z_score()

        relative_hedge = [price / hedge_closes[1] for price in hedge_closes[1:]]
        mean_hedge = sum(relative_hedge) / len(relative_hedge)
        spreads = [(value - mean_hedge) / mean_hedge * 100 for value in relative_hedge]
        std_spread = math.sqrt(sum(value ** 2 for value in spreads) / len(spreads))
        alpha = controller.processed_data["alpha"]
        beta = controller.processed_data["beta"]
        self.assertTrue(math.isfinite(alpha))
        self.assertTrue(math.isfinite(beta))
        self.assertAlmostEqual(mean_hedge, alpha + beta, places=9)
        self.assertAlmostEqual(spreads[-1], spread, places=9)
        self.assertAlmostEqual(spreads[-1] / std_spread, z_score, places=9)

    def test_flat_dominant_and_hedge_series_give_no_signal(self):
        controller = self.controller_with_closes([100.0] * 6, [50.0] * 6)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            result = controller.get_spread_and_z_score()

        self.assertIsNone(result)
