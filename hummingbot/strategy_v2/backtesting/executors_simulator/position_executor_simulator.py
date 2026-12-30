import pandas as pd

from hummingbot.core.data_type.common import TradeType
from hummingbot.strategy_v2.backtesting.executor_simulator_base import ExecutorSimulation, ExecutorSimulatorBase
from hummingbot.strategy_v2.executors.position_executor.data_types import PositionExecutorConfig
from hummingbot.strategy_v2.models.executors import CloseType


class PositionExecutorSimulator(ExecutorSimulatorBase):
    def simulate(self, df: pd.DataFrame, config: PositionExecutorConfig, trade_cost: float) -> ExecutorSimulation:
        last_timestamp = df['timestamp'].max()

        # Set up barriers
        tp = float(config.triple_barrier_config.take_profit) if config.triple_barrier_config.take_profit else None
        trailing_sl_trigger_pct = None
        trailing_sl_delta_pct = None
        if config.triple_barrier_config.trailing_stop:
            trailing_sl_trigger_pct = float(config.triple_barrier_config.trailing_stop.activation_price)
            trailing_sl_delta_pct = float(config.triple_barrier_config.trailing_stop.trailing_delta)
        tl = config.triple_barrier_config.time_limit if config.triple_barrier_config.time_limit else None
        tl_timestamp = config.timestamp + tl if tl else last_timestamp

        # Filter dataframe based on the conditions
        df_filtered = df[:tl_timestamp].copy()

        # Look for the entry only up to the time limit: a candle after it can no longer fill the entry order,
        # and matching one would skip the unfilled branch below and report TIME_LIMIT with no filled volume.
        if config.triple_barrier_config.open_order_type.is_limit_type():
            entry_condition = (df_filtered['close'] <= config.entry_price) if config.side == TradeType.BUY else (df_filtered['close'] >= config.entry_price)
            start_timestamp = df_filtered[entry_condition]['timestamp'].min()
        else:
            start_timestamp = df_filtered['timestamp'].min()

        df_filtered['net_pnl_pct'] = 0.0
        df_filtered['net_pnl_quote'] = 0.0
        df_filtered['cum_fees_quote'] = 0.0
        df_filtered['filled_amount_quote'] = 0.0
        df_filtered["current_position_average_price"] = float(config.entry_price)

        if pd.isna(start_timestamp):
            # The entry price was never reached, so the entry order never filled and no position was opened.
            # The live executor records this as EARLY_STOP, not TIME_LIMIT.
            return ExecutorSimulation(config=config, executor_simulation=df_filtered, close_type=CloseType.EARLY_STOP)

        entry_price = df.loc[start_timestamp, 'close']
        side_multiplier = 1 if config.side == TradeType.BUY else -1

        returns_df = df_filtered[start_timestamp:]
        returns = returns_df['close'].pct_change().fillna(0)
        cumulative_returns = (((1 + returns).cumprod() - 1) * side_multiplier) - 2 * trade_cost
        df_filtered.loc[start_timestamp:, 'net_pnl_pct'] = cumulative_returns
        df_filtered.loc[start_timestamp:, 'filled_amount_quote'] = float(config.amount) * entry_price
        df_filtered['net_pnl_quote'] = df_filtered['net_pnl_pct'] * df_filtered['filled_amount_quote']
        df_filtered['cum_fees_quote'] = 2 * trade_cost * df_filtered['filled_amount_quote']

        # Make sure the trailing stop pct rises linearly to the net p/l pct when above the trailing stop trigger pct (if any)
        if trailing_sl_trigger_pct is not None and trailing_sl_delta_pct is not None:
            df_filtered.loc[(df_filtered['net_pnl_pct'] > trailing_sl_trigger_pct).cummax(), 'ts'] = (
                df_filtered['net_pnl_pct'] - float(trailing_sl_delta_pct)
            ).cummax()

        # Determine the earliest close event
        first_tp_timestamp = df_filtered[df_filtered['net_pnl_pct'] > tp]['timestamp'].min() if tp else None
        first_sl_timestamp = None
        if config.triple_barrier_config.stop_loss:
            sl = float(config.triple_barrier_config.stop_loss)
            sl_price = entry_price * (1 - sl * side_multiplier)
            sl_condition = df_filtered['low'] <= sl_price if config.side == TradeType.BUY else df_filtered['high'] >= sl_price
            # The entry fills at the entry bar's close, so that bar's low/high (and earlier bars) happened before entry.
            sl_condition &= df_filtered['timestamp'] > start_timestamp
            first_sl_timestamp = df_filtered[sl_condition]['timestamp'].min()
        first_trailing_sl_timestamp = df_filtered[(~df_filtered['ts'].isna()) & (df_filtered['net_pnl_pct'] < df_filtered['ts'])]['timestamp'].min() if trailing_sl_delta_pct and trailing_sl_trigger_pct else None
        close_timestamp = min([timestamp for timestamp in [first_tp_timestamp, first_sl_timestamp, tl_timestamp, first_trailing_sl_timestamp] if not pd.isna(timestamp)])

        # Determine the close type
        if close_timestamp == first_tp_timestamp:
            close_type = CloseType.TAKE_PROFIT
        elif close_timestamp == first_sl_timestamp:
            close_type = CloseType.STOP_LOSS
        elif close_timestamp == first_trailing_sl_timestamp:
            close_type = CloseType.TRAILING_STOP
        else:
            close_type = CloseType.TIME_LIMIT

        # The stop loss is triggered by the bar's low (high for shorts), so it fills at the stop price,
        # or at the open when the bar opens beyond it, not at that bar's close.
        if close_type == CloseType.STOP_LOSS:
            exit_price = sl_price
            if 'open' in df_filtered.columns:
                bar_open = df_filtered.loc[close_timestamp, 'open']
                exit_price = min(exit_price, bar_open) if config.side == TradeType.BUY else max(exit_price, bar_open)
            df_filtered['exit_price'] = float('nan')
            df_filtered.loc[close_timestamp, 'exit_price'] = exit_price
            sl_pnl_pct = (exit_price / entry_price - 1) * side_multiplier - 2 * trade_cost
            df_filtered.loc[close_timestamp, 'net_pnl_pct'] = sl_pnl_pct
            df_filtered.loc[close_timestamp, 'net_pnl_quote'] = sl_pnl_pct * df_filtered.loc[close_timestamp, 'filled_amount_quote']

        # Set the final state of the DataFrame
        df_filtered = df_filtered[:close_timestamp]
        df_filtered.loc[df_filtered.index[-1], "filled_amount_quote"] = df_filtered["filled_amount_quote"].iloc[-1] * 2

        # Construct and return ExecutorSimulation object
        simulation = ExecutorSimulation(
            config=config,
            executor_simulation=df_filtered,
            close_type=close_type
        )
        return simulation
