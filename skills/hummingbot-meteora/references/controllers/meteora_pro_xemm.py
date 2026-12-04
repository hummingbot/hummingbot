"""Meteora Pro XEMM: limit-order ladders in a DLMM Pro pool, fills hedged on another venue.

Install: ``skills/hummingbot-meteora/scripts/install_controller.py meteora_pro_xemm``
(it copies ``meteora_pro_base.py`` too).

Cross-exchange market making with the maker leg inside an AMM:

- **Quotes.** Asks rest ``spread_pct`` above the hedge venue's mid price and
  bids ``spread_pct`` below it, ``levels`` ticks a side ``level_step_pct``
  apart, as two DLMM Pro limit orders. A level fills at exactly its tick's
  price, so a fill's size and price are known the moment the pool's price
  passes it.
- **Hedge.** Each pass, every tick the price has passed since the last pass
  is hedged with a market order on ``hedge_connector``: a filled ask (base
  sold in the pool) is bought back, a filled bid sold. A cancel's payout
  settles what the pass-by-pass hedges missed (a partly filled tick).
- **Re-quote.** When the hedge mid has moved ``requote_pct`` from where the
  ladders were placed, or they are ``max_order_age`` seconds old, both orders
  are cancelled and placed again.

Fills are read from the pool's price, not from the order: a tick is filled
once the pool's tick has moved past it. ``dry_run`` is true by default: the
pool side is pretended and hedges are logged, not sent. Run the hedge leg on
a paper-trade connector (``kucoin_paper_trade``) before a live one.
"""
import math
from decimal import Decimal
from typing import Any, Dict, List, Optional, Set

from pydantic import Field

from controllers.generic import meteora_pro_base as pro
from controllers.generic.meteora_pro_base import MAX_ORDER_TICKS, ZERO, align, ladder, ticks_for_pct
from hummingbot.core.data_type.common import MarketDict, PriceType, TradeType
from hummingbot.strategy_v2.executors.order_executor.data_types import ExecutionStrategy, OrderExecutorConfig
from hummingbot.strategy_v2.models.executor_actions import CreateExecutorAction, ExecutorAction


class MeteoraProXemmConfig(pro.MeteoraProConfigBase):
    controller_name: str = "meteora_pro_xemm"
    base_amount: Decimal = Field(default=ZERO, ge=0)
    quote_amount: Decimal = Field(default=ZERO, ge=0)
    hedge_connector: str = Field(default="kucoin_paper_trade")
    hedge_trading_pair: str = Field(default="SOL-USDT")
    levels: int = Field(default=3, ge=1, le=MAX_ORDER_TICKS)
    spread_pct: Decimal = Field(default=Decimal("0.15"), ge=0, json_schema_extra={"is_updatable": True})
    level_step_pct: Decimal = Field(default=Decimal("0.05"), gt=0, json_schema_extra={"is_updatable": True})
    base_per_level: Decimal = Field(default=Decimal("0.01"), gt=0)
    quote_per_level: Decimal = Field(default=Decimal("1"), gt=0)
    requote_pct: Decimal = Field(default=Decimal("0.1"), gt=0, json_schema_extra={"is_updatable": True})
    max_order_age: float = Field(default=600.0, gt=0, json_schema_extra={"is_updatable": True})
    # Hedges smaller than this (base units) wait until they add up.
    min_hedge_base: Decimal = Field(default=Decimal("0.001"), gt=0)
    stop: bool = Field(default=False, json_schema_extra={"is_updatable": True})

    def update_markets(self, markets: MarketDict) -> MarketDict:
        return markets.add_or_update(self.connector_name, self.trading_pair).add_or_update(
            self.hedge_connector, self.hedge_trading_pair
        )


class MeteoraProXemm(pro.MeteoraProController):
    def __init__(self, config: MeteoraProXemmConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.held = {"base": config.base_amount, "quote": config.quote_amount}
        self.orders: Dict[str, Optional[Dict[str, Any]]] = {"ask": None, "bid": None}
        self.hedged: Dict[str, Set[int]] = {"ask": set(), "bid": set()}
        self.placed_mid: Optional[Decimal] = None
        self.placed_at = 0.0
        #: Base to hedge: positive buys on the hedge venue, negative sells.
        self.owed = ZERO
        self.hedges: List[str] = []

    def hedge_mid(self) -> Decimal:
        mid = self.market_data_provider.get_price_by_type(
            self.config.hedge_connector, self.config.hedge_trading_pair, PriceType.MidPrice
        )
        if mid is None or mid != mid or mid <= 0:
            raise RuntimeError(f"no mid price on {self.config.hedge_connector} {self.config.hedge_trading_pair}")
        return Decimal(str(mid))

    def tick_of(self, price: Decimal) -> int:
        """The pool's tick at ``price`` (quote per base)."""
        return self.tick + round(math.log(price / Decimal(str(self.pool["price"]))) / math.log(1.0001))

    def _hedge_passed(self) -> None:
        """Owe a hedge for every leg the price passed since the last pass."""
        for side, order in self.orders.items():
            if order is None:
                continue
            for tick, amount in self.filled_legs(order):
                if tick in self.hedged[side]:
                    continue
                self.hedged[side].add(tick)
                if side == "ask":
                    self.owed += amount
                else:
                    self.owed -= amount / self.price_at(tick)
                self.note(f"{side} at tick {tick} filled: {amount} {'base' if side == 'ask' else 'quote'}")

    async def _cancel_all(self) -> None:
        for side, order in self.orders.items():
            if order is None:
                continue
            base, quote = await self.cancel(order)
            self.held["base"] += base
            self.held["quote"] += quote
            # True-up: what filled per the payout, less what was hedged already.
            passed = [a for t, a in order["legs"] if t in self.hedged[side]]
            if side == "ask" and not self.config.dry_run:
                self.owed += (order["placed"] - base) - sum(passed, ZERO)
            elif side == "bid" and not self.config.dry_run:
                hedged_base = sum((a / self.price_at(t) for t, a in order["legs"] if t in self.hedged[side]), ZERO)
                self.owed -= base - hedged_base
            self.orders[side] = None
            self.hedged[side] = set()

    async def work(self) -> None:
        c = self.config
        now = self.market_data_provider.time()
        if c.stop:
            await self._cancel_all()
            self.done = True
            self.note(f"Stopped. Pool side holds {self.held}; unhedged {self.owed:.9f} base")
            return
        self._hedge_passed()
        mid = self.hedge_mid()
        live = any(self.orders.values())
        moved = self.placed_mid is not None and abs(mid / self.placed_mid - 1) * 100 >= c.requote_pct
        if live and not moved and now - self.placed_at < c.max_order_age:
            return
        if live:
            await self._cancel_all()
        s = self.spacing
        step = max(s, align(ticks_for_pct(c.level_step_pct), s, up=True))
        ask0 = align(self.tick_of(mid * (1 + c.spread_pct / 100)), s, up=True)
        bid0 = align(self.tick_of(mid * (1 - c.spread_pct / 100)), s, up=False)
        plan = {
            "ask": (TradeType.SELL, ladder(ask0, step, c.levels, up=True), c.base_per_level, "base"),
            "bid": (TradeType.BUY, ladder(bid0, step, c.levels, up=False), c.quote_per_level, "quote"),
        }
        for side, (trade, ticks, size, token) in plan.items():
            legs, left = [], self.held[token]
            for t in ticks:
                if left < size:
                    break
                legs.append((t, size))
                left -= size
            order = await self.place(trade, legs, f"{side} quotes")
            if order is not None:
                self.held[token] -= order["placed"]
            self.orders[side] = order
        self.placed_mid, self.placed_at = mid, now

    def determine_executor_actions(self) -> List[ExecutorAction]:
        if abs(self.owed) < self.config.min_hedge_base:
            return []
        side = TradeType.BUY if self.owed > 0 else TradeType.SELL
        # The hedge venue rounds to its own step; nine places is SOL's precision.
        amount = abs(self.owed).quantize(Decimal("1e-9"))
        self.owed = ZERO
        line = f"hedge: {side.name} {amount} on {self.config.hedge_connector} {self.config.hedge_trading_pair}"
        self.hedges = [*self.hedges[-9:], line]
        if self.config.dry_run:
            self.note(f"DRY RUN would {line}")
            return []
        self.note(line.capitalize())
        return [CreateExecutorAction(
            controller_id=self.config.id,
            executor_config=OrderExecutorConfig(
                timestamp=self.market_data_provider.time(),
                connector_name=self.config.hedge_connector,
                trading_pair=self.config.hedge_trading_pair,
                side=side,
                amount=amount,
                execution_strategy=ExecutionStrategy.MARKET,
            ),
        )]

    def status_lines(self) -> List[str]:
        lines = [f"Pool side held: {self.held['base']} base, {self.held['quote']} quote; "
                 f"unhedged {self.owed:.9f} base"]
        for side, order in self.orders.items():
            if order is not None:
                lines.append(f"{side}: {order['address']} ticks {[t for t, _ in order['legs']]}, "
                             f"{len(self.hedged[side])} filled and hedged")
        lines.extend(self.hedges[-3:])
        return lines
