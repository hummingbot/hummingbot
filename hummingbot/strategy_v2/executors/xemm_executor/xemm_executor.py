import asyncio
import logging
from decimal import Decimal
from typing import Dict, List

from hummingbot.connector.connector_base import ConnectorBase, Union
from hummingbot.connector.utils import split_hb_trading_pair
from hummingbot.core.data_type.common import OrderType, PriceType, TradeType
from hummingbot.core.data_type.order_candidate import OrderCandidate
from hummingbot.core.event.events import (
    BuyOrderCompletedEvent,
    BuyOrderCreatedEvent,
    MarketOrderFailureEvent,
    OrderCancelledEvent,
    OrderFilledEvent,
    SellOrderCompletedEvent,
    SellOrderCreatedEvent,
)
from hummingbot.core.rate_oracle.rate_oracle import RateOracle
from hummingbot.core.rate_oracle.utils import normalize_token_symbol
from hummingbot.logger import HummingbotLogger
from hummingbot.strategy.strategy_v2_base import StrategyV2Base
from hummingbot.strategy_v2.executors.executor_base import ExecutorBase
from hummingbot.strategy_v2.executors.validation import are_tokens_interchangeable
from hummingbot.strategy_v2.executors.xemm_executor.data_types import XEMMExecutorConfig
from hummingbot.strategy_v2.models.base import RunnableStatus
from hummingbot.strategy_v2.models.executors import CloseType, TrackedOrder


class XEMMExecutor(ExecutorBase):
    _logger = None
    # How long to wait for a cancel to be confirmed before retrying the request.
    # The strategy's order tracker drops a repeated cancel for the same order for
    # CANCEL_EXPIRY_DURATION (60 s), so a shorter retry would be swallowed. Wait a
    # little past that window so the retry actually reaches the exchange.
    MAKER_CANCEL_CONFIRMATION_TIMEOUT = 65.0

    @classmethod
    def logger(cls) -> HummingbotLogger:
        if cls._logger is None:
            cls._logger = logging.getLogger(__name__)
        return cls._logger

    @staticmethod
    def _are_tokens_interchangeable(first_token: str, second_token: str):
        return are_tokens_interchangeable(first_token, second_token)

    def is_arbitrage_valid(self, pair1, pair2):
        base_asset1, _ = split_hb_trading_pair(pair1)
        base_asset2, _ = split_hb_trading_pair(pair2)
        return self._are_tokens_interchangeable(base_asset1, base_asset2)

    def __init__(self, strategy: StrategyV2Base, config: XEMMExecutorConfig, update_interval: float = 1.0,
                 max_retries: int = 10):
        # The markets being interchangeable is validated by XEMMExecutorConfig.
        self.config = config
        self.rate_oracle = RateOracle.get_instance()
        if config.maker_side == TradeType.BUY:
            self.maker_connector = config.buying_market.connector_name
            self.maker_trading_pair = config.buying_market.trading_pair
            self.maker_order_side = TradeType.BUY
            self.taker_connector = config.selling_market.connector_name
            self.taker_trading_pair = config.selling_market.trading_pair
            self.taker_order_side = TradeType.SELL
        else:
            self.maker_connector = config.selling_market.connector_name
            self.maker_trading_pair = config.selling_market.trading_pair
            self.maker_order_side = TradeType.SELL
            self.taker_connector = config.buying_market.connector_name
            self.taker_trading_pair = config.buying_market.trading_pair
            self.taker_order_side = TradeType.BUY

        # Set up quote conversion pair
        _, maker_quote = split_hb_trading_pair(self.maker_trading_pair)
        _, taker_quote = split_hb_trading_pair(self.taker_trading_pair)
        self.quote_conversion_pair = f"{taker_quote}-{maker_quote}"

        taker_connector = strategy.connectors[self.taker_connector]
        if not self.is_amm_connector(exchange=self.taker_connector):
            if OrderType.MARKET not in taker_connector.supported_order_types():
                raise ValueError(f"{self.taker_connector} does not support market orders.")
        self._taker_result_price = Decimal("1")
        self._maker_target_price = Decimal("1")
        self._tx_cost = Decimal("1")
        self._tx_cost_pct = Decimal("1")
        self._current_trade_profitability = Decimal("0")
        self.maker_order = None
        self.taker_order = None
        self.failed_orders = []
        # A cancel request is asynchronous. The maker order stays tracked until the
        # exchange confirms the cancel, so a fill that wins the cancel/fill race is
        # still seen by process_order_completed_event and hedged.
        self._maker_order_pending_cancel = False
        self._maker_cancel_requested_at = 0.0
        # Fills are tracked per maker order id. A fill can arrive after the cancel is
        # confirmed (the exchange may confirm CANCELED before all fills are fetched),
        # so the executor keeps the executed amount of closed maker orders and hedges
        # the unhedged delta as those late fills arrive.
        self._maker_filled_from_events: Dict[str, Decimal] = {}
        self._maker_executed_at_close: Dict[str, Decimal] = {}
        self._closed_maker_order_ids = set()
        # Every maker order that closed and every hedge that completed, so PnL and
        # fees cover all of them and not only the last maker and taker order.
        self._closed_maker_orders: List[TrackedOrder] = []
        self._completed_taker_orders: List[TrackedOrder] = []
        self._maker_hedged_amount = Decimal("0")
        self._hedge_in_flight_amount = Decimal("0")
        super().__init__(strategy=strategy,
                         connectors=[config.buying_market.connector_name, config.selling_market.connector_name],
                         config=config, update_interval=update_interval, max_retries=max_retries)

    async def validate_sufficient_balance(self):
        mid_price = self.get_price(self.maker_connector, self.maker_trading_pair,
                                   price_type=PriceType.MidPrice)
        maker_order_candidate = OrderCandidate(
            trading_pair=self.maker_trading_pair,
            is_maker=True,
            order_type=OrderType.LIMIT,
            order_side=self.maker_order_side,
            amount=self.config.order_amount,
            price=mid_price,)
        taker_order_candidate = OrderCandidate(
            trading_pair=self.taker_trading_pair,
            is_maker=False,
            order_type=OrderType.MARKET,
            order_side=self.taker_order_side,
            amount=self.config.order_amount,
            price=mid_price,)
        maker_adjusted_candidate = self.adjust_order_candidates(self.maker_connector, [maker_order_candidate])[0]
        taker_adjusted_candidate = self.adjust_order_candidates(self.taker_connector, [taker_order_candidate])[0]
        if maker_adjusted_candidate.amount == Decimal("0") or taker_adjusted_candidate.amount == Decimal("0"):
            self.close_type = CloseType.INSUFFICIENT_BALANCE
            self.logger().error("Not enough budget to open position.")
            self.stop()

    async def control_task(self):
        if self.status == RunnableStatus.RUNNING:
            await self.update_prices_and_tx_costs()
            await self.control_maker_order()
        elif self.status == RunnableStatus.SHUTTING_DOWN:
            await self.control_shutdown_process()

    async def control_maker_order(self):
        if self.maker_order is None:
            await self.create_maker_order()
        else:
            await self.control_update_maker_order()

    async def update_prices_and_tx_costs(self):
        self._taker_result_price = await self.get_resulting_price_for_amount(
            connector=self.taker_connector,
            trading_pair=self.taker_trading_pair,
            is_buy=self.taker_order_side == TradeType.BUY,
            order_amount=self.config.order_amount)
        await self.update_tx_costs()
        if self.taker_order_side == TradeType.BUY:
            # Maker is SELL: profitability = (maker_price - taker_price) / maker_price
            # To achieve target: maker_price = taker_price / (1 - target_profitability - tx_cost_pct)
            self._maker_target_price = self._taker_result_price / (Decimal("1") - self.config.target_profitability - self._tx_cost_pct)
        else:
            # Maker is BUY: profitability = (taker_price - maker_price) / maker_price
            # To achieve target: maker_price = taker_price / (1 + target_profitability + tx_cost_pct)
            self._maker_target_price = self._taker_result_price / (Decimal("1") + self.config.target_profitability + self._tx_cost_pct)

    async def update_tx_costs(self):
        base, quote = split_hb_trading_pair(trading_pair=self.config.buying_market.trading_pair)
        # Costs are expressed in the asset the base token stands for (WETH is ETH), looked
        # up in the equivalent tokens map. The symbol's spelling says nothing about it.
        base_asset = normalize_token_symbol(base, self.config.buying_market.connector_name)
        taker_fee_task = asyncio.create_task(self.get_tx_cost_in_asset(
            exchange=self.taker_connector,
            trading_pair=self.taker_trading_pair,
            order_type=OrderType.MARKET,
            is_buy=self.taker_order_side == TradeType.BUY,
            order_amount=self.config.order_amount,
            asset=base_asset
        ))
        maker_fee_task = asyncio.create_task(self.get_tx_cost_in_asset(
            exchange=self.maker_connector,
            trading_pair=self.maker_trading_pair,
            order_type=OrderType.LIMIT,
            is_buy=self.maker_order_side == TradeType.BUY,
            order_amount=self.config.order_amount,
            asset=base_asset
        ))

        taker_fee, maker_fee = await asyncio.gather(taker_fee_task, maker_fee_task)
        self._tx_cost = taker_fee + maker_fee
        self._tx_cost_pct = self._tx_cost / self.config.order_amount

    async def get_tx_cost_in_asset(self, exchange: str, trading_pair: str, is_buy: bool, order_amount: Decimal,
                                   asset: str, order_type: OrderType = OrderType.MARKET):
        connector = self.connectors[exchange]
        if self.is_amm_connector(exchange=exchange):
            gas_cost = connector.network_transaction_fee
            conversion_price = RateOracle.get_instance().get_pair_rate(f"{asset}-{gas_cost.token}")
            if conversion_price is None:
                self.logger().warning(f"Could not get conversion rate for {asset}-{gas_cost.token}")
                return Decimal("0")
            return gas_cost.amount / conversion_price
        else:
            fee = connector.get_fee(
                base_currency=asset,
                quote_currency=trading_pair.split("-")[1],
                order_type=order_type,
                order_side=TradeType.BUY if is_buy else TradeType.SELL,
                amount=order_amount,
                price=self._taker_result_price,
                is_maker=order_type.is_limit_type(),
            )
            return fee.fee_amount_in_token(
                trading_pair=trading_pair,
                price=self._taker_result_price,
                order_amount=order_amount,
                token=asset,
                connector_name=exchange,
            )

    async def get_resulting_price_for_amount(self, connector: str, trading_pair: str, is_buy: bool,
                                             order_amount: Decimal):
        return await self.connectors[connector].get_quote_price(trading_pair, is_buy, order_amount)

    async def create_maker_order(self):
        order_id = self.place_order(
            connector_name=self.maker_connector,
            trading_pair=self.maker_trading_pair,
            order_type=OrderType.LIMIT,
            side=self.maker_order_side,
            amount=self.config.order_amount,
            price=self._maker_target_price)
        self.maker_order = TrackedOrder(order_id=order_id)
        self.logger().info(f"Created maker order {order_id} at price {self._maker_target_price}.")

    async def control_shutdown_process(self):
        if self.maker_order is not None and self.maker_order.order_id not in self._closed_maker_order_ids:
            # A maker order is not settled yet, for example a replacement posted before a
            # late fill of the previous order arrived. Nothing reprices it any more, so
            # cancel it if it is still resting. Its fills are hedged when its cancelled or
            # completed event arrives. An order can be done before that event is
            # processed, so wait for the event: stopping now would leave them unhedged.
            if self._is_maker_order_live():
                self._request_maker_cancel()
            return
        taker_done = self.taker_order is None or self.taker_order.is_done
        if taker_done and self._hedge_in_flight_amount == Decimal("0"):
            unhedged_amount = self._maker_executed_amount() - self._maker_hedged_amount
            if unhedged_amount > Decimal("0"):
                self.logger().warning(
                    f"Maker fill of {unhedged_amount} is left unhedged: it is below the minimum order on "
                    f"{self.taker_connector} {self.taker_trading_pair}.")
            self.logger().info("Both orders are done, executor terminated.")
            self.stop()

    def _is_maker_order_live(self) -> bool:
        return (self.maker_order is not None
                and self.maker_order.order_id not in self._closed_maker_order_ids
                and not self.maker_order.is_done)

    def _request_maker_cancel(self):
        """Cancel the maker order, or retry a cancel that was not confirmed in time."""
        if self._maker_order_pending_cancel:
            elapsed = self._strategy.current_timestamp - self._maker_cancel_requested_at
            if elapsed < self.MAKER_CANCEL_CONFIRMATION_TIMEOUT:
                return
            self.logger().warning(
                f"Cancel for maker order {self.maker_order.order_id} was not confirmed in "
                f"{elapsed:.1f}s. Retrying the cancel.")
        else:
            self.logger().info(f"Cancelling maker order {self.maker_order.order_id} before shutting down.")
        self._cancel_maker_order()

    async def control_update_maker_order(self):
        if self._maker_order_pending_cancel:
            elapsed = self._strategy.current_timestamp - self._maker_cancel_requested_at
            if elapsed < self.MAKER_CANCEL_CONFIRMATION_TIMEOUT:
                return
            self.logger().warning(
                f"Cancel for maker order {self.maker_order.order_id} was not confirmed in "
                f"{elapsed:.1f}s. Retrying the cancel.")
            self._maker_order_pending_cancel = False
        await self.update_current_trade_profitability()
        net_profitability = self._current_trade_profitability - self._tx_cost_pct
        if net_profitability < self.config.min_profitability:
            self.logger().info(f"Order {self.maker_order.order_id} profitability {net_profitability} is below minimum profitability {self.config.min_profitability}. Cancelling order.")
            self._cancel_maker_order()
        elif net_profitability > self.config.max_profitability:
            self.logger().info(f"Order {self.maker_order.order_id} profitability {net_profitability} is above maximum profitability {self.config.max_profitability}. Cancelling order.")
            self._cancel_maker_order()

    def _cancel_maker_order(self):
        # Keep maker_order set until the cancel is confirmed: the exchange may fill the
        # order first, and a late fill must still trigger the taker hedge.
        self._maker_order_pending_cancel = True
        self._maker_cancel_requested_at = self._strategy.current_timestamp
        self._strategy.cancel(self.maker_connector, self.maker_trading_pair, self.maker_order.order_id)

    async def update_current_trade_profitability(self):
        trade_profitability = Decimal("0")
        if self.maker_order and self.maker_order.order and self.maker_order.order.is_open:
            maker_price = self.maker_order.order.price
            # Get the conversion rate to normalize prices to the same quote asset
            try:
                conversion_rate = await self.get_quote_asset_conversion_rate()
                if self.maker_order_side == TradeType.BUY:
                    # If maker is buying, normalize taker (sell) price to maker quote asset
                    normalized_taker_price = self._taker_result_price * conversion_rate
                    trade_profitability = (normalized_taker_price - maker_price) / maker_price
                else:
                    # If maker is selling, normalize taker (buy) price to maker quote asset
                    normalized_taker_price = self._taker_result_price * conversion_rate
                    trade_profitability = (maker_price - normalized_taker_price) / maker_price
            except Exception as e:
                self.logger().error(f"Error calculating trade profitability: {e}")
                return Decimal("0")
        self._current_trade_profitability = trade_profitability
        return trade_profitability

    def process_order_created_event(self,
                                    event_tag: int,
                                    market: ConnectorBase,
                                    event: Union[BuyOrderCreatedEvent, SellOrderCreatedEvent]):
        if self.maker_order and event.order_id == self.maker_order.order_id:
            self.logger().info(f"Maker order {event.order_id} created.")
            self.maker_order.order = self.get_in_flight_order(self.maker_connector, event.order_id)
        elif self.taker_order and event.order_id == self.taker_order.order_id:
            self.logger().info(f"Taker order {event.order_id} created.")
            self.taker_order.order = self.get_in_flight_order(self.taker_connector, event.order_id)

    def process_order_completed_event(self,
                                      event_tag: int,
                                      market: ConnectorBase,
                                      event: Union[BuyOrderCompletedEvent, SellOrderCompletedEvent]):
        if self.maker_order and event.order_id == self.maker_order.order_id:
            self.logger().info(f"Maker order {event.order_id} completed. Executing taker order.")
            self._maker_order_pending_cancel = False
            self._record_maker_order_closed(self.maker_order, event.base_asset_amount)
            self._hedge_unhedged_maker_fills()
            self._status = RunnableStatus.SHUTTING_DOWN
        elif self.taker_order and event.order_id == self.taker_order.order_id:
            # The hedge is done. Hedge any maker fill that arrived while it was in flight.
            self._completed_taker_orders.append(self.taker_order)
            self._hedge_in_flight_amount = Decimal("0")
            self._hedge_unhedged_maker_fills()

    def process_order_canceled_event(self, event_tag: int, market: ConnectorBase, event: OrderCancelledEvent):
        if self.maker_order and event.order_id == self.maker_order.order_id:
            self._maker_order_pending_cancel = False
            if self.maker_order.order is None:
                # The created event has not been processed yet: read the order from the
                # connector so fills that already reached it are counted.
                self.maker_order.order = self.get_in_flight_order(self.maker_connector, event.order_id)
            # The cancel can be confirmed before every fill has reached the tracked
            # order. Fills that arrive later are hedged by process_order_filled_event.
            executed_amount = self.maker_order.executed_amount_base
            self._record_maker_order_closed(self.maker_order, executed_amount)
            hedged = self._hedge_unhedged_maker_fills()
            if executed_amount > Decimal("0") or hedged or self._hedge_in_flight_amount > Decimal("0"):
                # The cancel and a fill raced and the fill won: hedge what executed
                # before letting the order go.
                self.logger().info(
                    f"Maker order {event.order_id} was cancelled after executing {executed_amount}. "
                    f"Executing taker order to hedge the executed amount.")
                self._status = RunnableStatus.SHUTTING_DOWN
            else:
                self.logger().info(f"Maker order {event.order_id} cancelled.")
                self.maker_order = None

    def process_order_filled_event(self, event_tag: int, market: ConnectorBase, event: OrderFilledEvent):
        if event.order_id in self._closed_maker_order_ids or (
                self.maker_order and event.order_id == self.maker_order.order_id):
            self._maker_filled_from_events[event.order_id] = (
                self._maker_filled_from_events.get(event.order_id, Decimal("0")) + event.amount)
            if event.order_id in self._closed_maker_order_ids:
                # A late fill for an order that is already closed: hedge the delta.
                self.logger().info(
                    f"Late fill of {event.amount} for closed maker order {event.order_id}. Hedging the delta.")
                self._hedge_unhedged_maker_fills()
                self._status = RunnableStatus.SHUTTING_DOWN
                if self._is_maker_order_live():
                    # A replacement was posted before this fill arrived. The executor
                    # stops repricing once it shuts down, so cancel it now.
                    self._request_maker_cancel()

    def _record_maker_order_closed(self, maker_order: TrackedOrder, executed_amount: Decimal):
        order_id = maker_order.order_id
        if order_id not in self._closed_maker_order_ids:
            self._closed_maker_orders.append(maker_order)
        self._closed_maker_order_ids.add(order_id)
        self._maker_executed_at_close[order_id] = max(
            executed_amount, self._maker_executed_at_close.get(order_id, Decimal("0")))

    def _maker_executed_amount(self) -> Decimal:
        return sum(
            (max(self._maker_executed_at_close.get(order_id, Decimal("0")),
                 self._maker_filled_from_events.get(order_id, Decimal("0")))
             for order_id in self._closed_maker_order_ids),
            Decimal("0"))

    def _hedge_unhedged_maker_fills(self) -> bool:
        """Place one taker order for the maker fills that are not hedged yet."""
        if self._hedge_in_flight_amount > Decimal("0"):
            return False
        unhedged_amount = self._maker_executed_amount() - self._maker_hedged_amount
        if unhedged_amount <= Decimal("0"):
            return False
        # The taker connector rounds the amount down to its step. Only what it will send
        # counts as hedged; the rest stays pending and goes into the next hedge.
        hedge_amount = self._quantize_taker_amount(unhedged_amount)
        if not self._is_above_taker_minimum(hedge_amount):
            # The taker exchange would reject this order, and retrying the same amount
            # would use up the retries. Keep it pending: it is hedged together with
            # the next fill.
            self.logger().info(
                f"Unhedged maker fill of {unhedged_amount} is below the minimum order on "
                f"{self.taker_connector} {self.taker_trading_pair}. Waiting for more fills to hedge it.")
            return False
        self._maker_hedged_amount += hedge_amount
        self._hedge_in_flight_amount = hedge_amount
        taker_order_id = self.place_order(
            connector_name=self.taker_connector,
            trading_pair=self.taker_trading_pair,
            order_type=OrderType.MARKET,
            side=self.taker_order_side,
            amount=hedge_amount)
        self.taker_order = TrackedOrder(order_id=taker_order_id)
        return True

    def _quantize_taker_amount(self, amount: Decimal) -> Decimal:
        if self.is_amm_connector(exchange=self.taker_connector):
            return amount
        return self.connectors[self.taker_connector].quantize_order_amount(self.taker_trading_pair, amount)

    def _is_above_taker_minimum(self, amount: Decimal) -> bool:
        """Whether the taker exchange accepts a market order of this quantized amount."""
        if self.is_amm_connector(exchange=self.taker_connector):
            return True
        connector = self.connectors[self.taker_connector]
        trading_rule = self.get_trading_rules(self.taker_connector, self.taker_trading_pair)
        # The price the connector itself uses to value a market order in its minimum
        # notional check. The quote for the full order amount can be worse than this
        # and would hold back a hedge the exchange accepts.
        price = connector.get_price(self.taker_trading_pair, False)
        return (amount > Decimal("0")
                and amount >= trading_rule.min_order_size
                and amount * price >= trading_rule.min_notional_size)

    def process_order_failed_event(self, _, market, event: MarketOrderFailureEvent):
        if self.maker_order and self.maker_order.order_id == event.order_id:
            self.failed_orders.append(self.maker_order)
            self.maker_order = None
            self._maker_order_pending_cancel = False
            self._current_retries += 1
        elif self.taker_order and self.taker_order.order_id == event.order_id:
            self.failed_orders.append(self.taker_order)
            self._current_retries += 1
            # Retry only the amount that still needs hedging. Do not fall back to the
            # configured order amount: after a partial maker fill that would over-hedge.
            failed_amount = self._hedge_in_flight_amount
            self._hedge_in_flight_amount = Decimal("0")
            self._maker_hedged_amount -= failed_amount
            self.taker_order = None
            self._hedge_unhedged_maker_fills()

    def get_custom_info(self) -> Dict:
        # Since we can't make this method async, we'll skip the profitability calculation
        # The profitability will still be shown in the status message which is async
        return {
            "side": self.config.maker_side,
            "maker_connector": self.maker_connector,
            "maker_trading_pair": self.maker_trading_pair,
            "taker_connector": self.taker_connector,
            "taker_trading_pair": self.taker_trading_pair,
            "min_profitability": self.config.min_profitability,
            "target_profitability_pct": self.config.target_profitability,
            "max_profitability": self.config.max_profitability,
            "trade_profitability": self._current_trade_profitability,
            "tx_cost": self._tx_cost,
            "tx_cost_pct": self._tx_cost_pct,
            "taker_price": self._taker_result_price,
            "maker_target_price": self._maker_target_price,
            "net_profitability": self._current_trade_profitability - self._tx_cost_pct,
            "order_amount": self.config.order_amount,
        }

    def early_stop(self, keep_position: bool = False):
        if self.maker_order and self.maker_order.order and self.maker_order.order.is_open:
            if not self._maker_order_pending_cancel:
                self.logger().info(f"Cancelling maker order {self.maker_order.order_id}.")
                self._strategy.cancel(self.maker_connector, self.maker_trading_pair, self.maker_order.order_id)
        self.close_type = CloseType.POSITION_HOLD if keep_position else CloseType.EARLY_STOP
        self.stop()

    def _all_maker_orders(self) -> List[TrackedOrder]:
        orders = list(self._closed_maker_orders)
        if self.maker_order is not None and all(order is not self.maker_order for order in orders):
            orders.append(self.maker_order)
        return orders

    def _all_taker_orders(self) -> List[TrackedOrder]:
        orders = list(self._completed_taker_orders)
        if self.taker_order is not None and all(order is not self.taker_order for order in orders):
            orders.append(self.taker_order)
        return orders

    def get_cum_fees_quote(self) -> Decimal:
        maker_orders = self._all_maker_orders()
        taker_orders = self._all_taker_orders()
        if self.is_closed and maker_orders and taker_orders:
            return sum((order.cum_fees_quote for order in maker_orders + taker_orders), Decimal("0"))
        else:
            return Decimal("0")

    def get_net_pnl_quote(self) -> Decimal:
        maker_orders = self._all_maker_orders()
        taker_orders = self._all_taker_orders()
        if self.is_closed and maker_orders and taker_orders and all(order.is_done for order in taker_orders):
            maker_pnl = sum((order.executed_amount_base * order.average_executed_price for order in maker_orders),
                            Decimal("0"))
            taker_pnl = sum((order.executed_amount_base * order.average_executed_price for order in taker_orders),
                            Decimal("0"))
            return taker_pnl - maker_pnl - self.get_cum_fees_quote()
        else:
            return Decimal("0")

    def get_net_pnl_pct(self) -> Decimal:
        pnl_quote = self.get_net_pnl_quote()
        return pnl_quote / self.config.order_amount

    async def get_quote_asset_conversion_rate(self) -> Decimal:
        """
        Fetch the conversion rate between the quote assets of the buying and selling markets.
        Example: For M3M3/USDT and M3M3/USDC, fetch the USDC/USDT rate.
        """
        try:
            conversion_rate = self.rate_oracle.get_pair_rate(self.quote_conversion_pair)
            if conversion_rate is None:
                self.logger().error(f"Could not fetch conversion rate for {self.quote_conversion_pair}")
                raise ValueError(f"Could not fetch conversion rate for {self.quote_conversion_pair}")
            return conversion_rate
        except Exception as e:
            self.logger().error(f"Error fetching conversion rate for {self.quote_conversion_pair}: {e}")
            raise

    def to_format_status(self):
        return f"""
Maker Side: {self.maker_order_side}
-----------------------------------------------------------------------------------------------------------------------
    - Maker: {self.maker_connector} {self.maker_trading_pair} | Taker: {self.taker_connector} {self.taker_trading_pair}
    - Min profitability: {self.config.min_profitability * 100:.2f}% | Target profitability: {self.config.target_profitability * 100:.2f}% | Max profitability: {self.config.max_profitability * 100:.2f}% | Current profitability: {(self._current_trade_profitability - self._tx_cost_pct) * 100:.2f}%
    - Trade profitability: {self._current_trade_profitability * 100:.2f}% | Tx cost: {self._tx_cost_pct * 100:.2f}%
    - Taker result price: {self._taker_result_price:.3f} | Tx cost: {self._tx_cost:.3f} {self.maker_trading_pair.split('-')[-1]} | Order amount (Base): {self.config.order_amount:.2f}
-----------------------------------------------------------------------------------------------------------------------
"""
