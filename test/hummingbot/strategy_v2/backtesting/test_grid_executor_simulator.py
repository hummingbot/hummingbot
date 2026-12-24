import unittest
from decimal import Decimal

import pandas as pd

from hummingbot.core.data_type.common import OrderType, TradeType
from hummingbot.strategy_v2.backtesting.executors_simulator.grid_executor_simulator import GridExecutorSimulator
from hummingbot.strategy_v2.executors.grid_executor.data_types import GridExecutorConfig
from hummingbot.strategy_v2.executors.position_executor.data_types import TripleBarrierConfig

T0 = 1_700_000_000


def _make_df(rows):
    """rows: (offset_seconds, open, high, low, close)"""
    df = pd.DataFrame(
        [
            {"timestamp": T0 + offset, "open": o, "high": h, "low": l, "close": c}
            for offset, o, h, l, c in rows
        ]
    )
    df.index = df["timestamp"]
    return df


def _make_config(side=TradeType.BUY, **overrides):
    base = dict(
        timestamp=T0,
        connector_name="binance_perpetual",
        trading_pair="BTC-USDC",
        start_price=Decimal("100"),
        end_price=Decimal("200"),
        limit_price=Decimal("0"),
        side=side,
        total_amount_quote=Decimal("1000"),
        min_spread_between_orders=Decimal("0.001"),
        min_order_amount_quote=Decimal("10"),
        max_open_orders=100,
        max_orders_per_batch=None,
        order_frequency=0,
        triple_barrier_config=TripleBarrierConfig(
            take_profit=Decimal("0.01"),
            open_order_type=OrderType.LIMIT,
            take_profit_order_type=OrderType.LIMIT,
        ),
    )
    base.update(overrides)
    return GridExecutorConfig(**base)


def _entries(simulation):
    return sorted(event["price"] for event in simulation.fill_events if event["side"] == "entry")


class TestGridExecutorSimulatorTouchRule(unittest.TestCase):
    """A grid level fills only when the candle traded through it."""

    def test_buy_level_above_high_does_not_fill(self):
        # old rule was `low <= level`, so every level above the close filled at a price
        # the candle never traded.
        df = _make_df([(0, 150, 160, 140, 150), (60, 150, 160, 140, 150)])
        simulation = GridExecutorSimulator().simulate(df, _make_config(), trade_cost=0.0)
        entries = _entries(simulation)
        self.assertTrue(entries)
        self.assertLessEqual(max(entries), 160)
        self.assertGreaterEqual(min(entries), 140)

    def test_sell_level_below_low_does_not_fill(self):
        df = _make_df([(0, 150, 160, 140, 150), (60, 150, 160, 140, 150)])
        simulation = GridExecutorSimulator().simulate(
            df, _make_config(side=TradeType.SELL), trade_cost=0.0
        )
        entries = _entries(simulation)
        self.assertTrue(entries)
        self.assertLessEqual(max(entries), 160)
        self.assertGreaterEqual(min(entries), 140)

    def test_take_profit_still_uses_high_for_buy(self):
        df = _make_df([(0, 150, 150.5, 149.5, 150), (60, 150, 160, 150, 155)])
        config = _make_config(max_open_orders=1, max_orders_per_batch=1)
        simulation = GridExecutorSimulator().simulate(df, config, trade_cost=0.0)
        self.assertTrue([event for event in simulation.fill_events if event["side"] == "tp"])


class TestGridExecutorSimulatorOrderAdmission(unittest.TestCase):
    """Placement mirrors GridExecutor.get_open_orders_to_create()."""

    def setUp(self):
        # one candle that spans the whole grid
        self.wide = _make_df([(0, 150, 200, 100, 150)])

    def test_max_open_orders_caps_resting_orders(self):
        # The cap is checked before each batch, not inside it. batch=1 makes the
        # loop stop at exactly max_open_orders, on the levels closest to the open.
        config = _make_config(max_open_orders=3, max_orders_per_batch=1, order_frequency=0)
        simulation = GridExecutorSimulator().simulate(self.wide, config, trade_cost=0.0)
        entries = _entries(simulation)
        self.assertEqual(len(entries), 3)
        levels = simulation.grid_level_prices
        expected = sorted(levels, key=lambda price: abs(price - 150))[:3]
        self.assertEqual(entries, sorted(expected))

    def test_one_batch_can_exceed_max_open_orders(self):
        # Live returns the whole batch once any slot is free, so 4 resting and a
        # batch of 4 with max_open_orders 5 becomes 8.
        level_prices = [float(price) for price in range(100, 120)]
        level_state = [None] * len(level_prices)
        resting = {0, 1, 2, 3}
        config = _make_config(max_open_orders=5, max_orders_per_batch=4, order_frequency=60)
        GridExecutorSimulator._rest_open_orders(
            config, level_prices, level_state, resting,
            mid=110.0, now=float(T0), last_creation_ts=float("-inf"),
        )
        self.assertEqual(len(resting), 8)

    def test_frequency_larger_than_timestamp_still_places(self):
        # last_creation starts at -inf. A zero sentinel would skip this bar:
        # 0 > now - frequency when frequency > now.
        df = _make_df([(0, 150, 200, 100, 150)])
        df["timestamp"] = 10
        df.index = df["timestamp"]
        config = _make_config(max_open_orders=3, max_orders_per_batch=1, order_frequency=100)
        simulation = GridExecutorSimulator().simulate(df, config, trade_cost=0.0)
        self.assertEqual(len(_entries(simulation)), 1)

    def test_zero_frequency_keeps_resting_until_full(self):
        # order_frequency 0 lets the live executor place another batch on the next tick,
        # so within one bar the simulator keeps going until max_open_orders is reached.
        config = _make_config(max_open_orders=5, max_orders_per_batch=1, order_frequency=0)
        simulation = GridExecutorSimulator().simulate(self.wide, config, trade_cost=0.0)
        self.assertEqual(len(_entries(simulation)), 5)

    def test_positive_frequency_places_one_batch_per_bar(self):
        df = _make_df([(0, 150, 200, 100, 150), (60, 150, 200, 100, 150), (120, 150, 200, 100, 150)])
        config = _make_config(max_open_orders=5, max_orders_per_batch=1, order_frequency=60)
        simulation = GridExecutorSimulator().simulate(df, config, trade_cost=0.0)
        self.assertEqual(len(_entries(simulation)), 3)

    def test_activation_bounds_filters_placement(self):
        config = _make_config(max_open_orders=100, activation_bounds=Decimal("0.1"))
        simulation = GridExecutorSimulator().simulate(self.wide, config, trade_cost=0.0)
        entries = _entries(simulation)
        self.assertTrue(entries)
        # buy side: only levels at or above mid * (1 - bounds) may rest
        self.assertGreaterEqual(min(entries), 135)

    def test_gap_through_resting_buy_fills_at_the_open(self):
        # Two levels, 100 and 200. The first bar rests 100 without trading it.
        # The next bar opens at 90 and never reaches 100. The order was already
        # on the book, so it fills at 90 and frees the slot. The bar after that
        # can rest and trade 200. Filling at 100 would book a price the gap bar
        # never printed, and leaving it resting would block 200.
        df = _make_df([
            (0, 140, 145, 130, 140),
            (60, 90, 95, 85, 90),
            (120, 200, 210, 190, 200),
        ])
        config = _make_config(
            max_open_orders=1,
            max_orders_per_batch=1,
            order_frequency=60,
            min_spread_between_orders=Decimal("0.5"),
        )
        simulation = GridExecutorSimulator().simulate(df, config, trade_cost=0.0)
        self.assertEqual(simulation.grid_level_prices, [100.0, 200.0])
        entries = [event for event in simulation.fill_events if event["side"] == "entry"]
        self.assertEqual([event["price"] for event in entries], [90.0, 200.0])

    def test_gap_through_resting_sell_fills_at_the_open(self):
        df = _make_df([
            (0, 160, 170, 155, 160),
            (60, 210, 220, 205, 210),
        ])
        config = _make_config(
            side=TradeType.SELL,
            max_open_orders=1,
            max_orders_per_batch=1,
            order_frequency=60,
            min_spread_between_orders=Decimal("0.5"),
        )
        simulation = GridExecutorSimulator().simulate(df, config, trade_cost=0.0)
        entries = [event for event in simulation.fill_events if event["side"] == "entry"]
        self.assertEqual([event["price"] for event in entries], [210.0])

    def test_order_placed_this_candle_does_not_fill_outside_the_range(self):
        # Same levels, but the order is created on this candle. A buy at 100
        # must not fill just because the low is above it.
        df = _make_df([(0, 140, 145, 130, 140)])
        config = _make_config(
            max_open_orders=1,
            max_orders_per_batch=1,
            order_frequency=60,
            min_spread_between_orders=Decimal("0.5"),
        )
        simulation = GridExecutorSimulator().simulate(df, config, trade_cost=0.0)
        self.assertEqual(_entries(simulation), [])

    def test_missing_open_column_falls_back_to_close(self):
        df = _make_df([(0, 150, 200, 100, 150)]).drop(columns=["open"])
        config = _make_config(max_open_orders=3, max_orders_per_batch=1, order_frequency=0)
        simulation = GridExecutorSimulator().simulate(df, config, trade_cost=0.0)
        self.assertEqual(len(_entries(simulation)), 3)


if __name__ == "__main__":
    unittest.main()
