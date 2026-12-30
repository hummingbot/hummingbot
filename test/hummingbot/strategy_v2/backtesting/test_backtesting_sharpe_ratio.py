import unittest
from decimal import Decimal

from hummingbot.core.data_type.common import TradeType
from hummingbot.strategy_v2.backtesting.backtesting_engine_base import BacktestingEngineBase
from hummingbot.strategy_v2.models.executors import CloseType


class _Executor:
    def __init__(self, net_pnl_quote):
        self._net_pnl_quote = Decimal(str(net_pnl_quote))

    def to_dict(self):
        return {
            "close_type": CloseType.TAKE_PROFIT,
            "net_pnl_quote": self._net_pnl_quote,
            "cum_fees_quote": Decimal("0"),
            "filled_amount_quote": Decimal("100"),
            "side": TradeType.BUY,
            "timestamp": 0,
        }


def _sharpe(pnl_path):
    # pnl_path is as simulate_execution records it: the first candle is
    # recorded before any executor action, so it starts at 0 PnL.
    executors = [_Executor(1)]
    timeseries = [{"total_pnl": pnl} for pnl in pnl_path]
    result = BacktestingEngineBase.summarize_results(
        executors, total_amount_quote=1000, pnl_timeseries=timeseries
    )
    return result["sharpe_ratio"]


def _sharpe_from_executor_pnls(pnls):
    executors = [_Executor(pnl) for pnl in pnls]
    result = BacktestingEngineBase.summarize_results(executors, total_amount_quote=1000)
    return result["sharpe_ratio"]


class TestBacktestingSharpeRatio(unittest.TestCase):
    def test_steady_path_scores_far_above_volatile_path_with_same_drift(self):
        steady = [float(i) for i in range(101)]
        volatile = [0.0]
        pnl = 0.0
        for i in range(100):
            pnl += 11 if i % 2 == 0 else -9
            volatile.append(pnl)
        self.assertGreater(_sharpe(steady), 10)
        self.assertLess(_sharpe(volatile), 0.5)

    def test_single_gain_timing_does_not_change_the_score_much(self):
        late = [0.0] * 100 + [100.0]
        early = [0.0, 0.0] + [100.0] * 99
        self.assertAlmostEqual(_sharpe(late), _sharpe(early), delta=0.05)
        self.assertAlmostEqual(_sharpe(late), 0.1, delta=0.05)

    def test_first_trade_return_counts(self):
        # A large first loss followed by small gains is a losing path overall;
        # omitting the first return flips the sign of the score.
        self.assertAlmostEqual(_sharpe_from_executor_pnls([-100, 5, 6]), -0.48, delta=0.01)
        self.assertAlmostEqual(_sharpe([0.0, -100.0, -95.0, -89.0]), -0.48, delta=0.01)

    def test_steady_path_score_includes_starting_equity(self):
        steady = [float(i) for i in range(101)]
        self.assertAlmostEqual(_sharpe(steady), 36.14, delta=0.05)

    def test_two_candle_timeseries_has_no_extra_starting_period(self):
        # Recorded as [0, 100]: one observed return, so no Sharpe score.
        # Prepending another starting point would invent a 0% return
        # before it and report 0.707.
        self.assertEqual(_sharpe([0.0, 100.0]), 0.0)

    def test_further_losses_on_negative_equity_score_below_zero(self):
        # Equity 1000 -> -100 -> -200 -> -400: every step is a loss, so the
        # score must be negative even though equity itself is negative.
        self.assertLess(_sharpe([0.0, -1100.0, -1200.0, -1400.0]), 0)


if __name__ == "__main__":
    unittest.main()
