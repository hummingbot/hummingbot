"""Meteora Pro Ladder: market making with limit orders inside a DLMM Pro pool.

Install: ``skills/hummingbot-meteora/scripts/install_controller.py meteora_pro_ladder``
(it copies ``meteora_pro_base.py`` too).

It rests an ask ladder above the pool's price and a bid ladder below it, as
two DLMM Pro limit orders. No liquidity curve is involved, so there is no
impermanent loss: a level that fills sold or bought exactly its amount at
exactly its tick's price, and earned the maker's share of the swap fee on it.

- **Ladder.** ``levels`` ticks a side, ``level_step_pct`` apart, the first
  ``first_level_pct`` from the price. Asks rest ``base_per_level`` each, bids
  ``quote_per_level`` each.
- **Re-centre.** When the price has moved ``recenter_pct`` from where the
  ladders were placed, or they are ``max_order_age`` seconds old, both orders
  are cancelled (paying out what filled and what did not) and placed again
  around the price. Filled proceeds sit in the order until a cancel, so
  ``max_order_age`` is also how often inventory comes back to the wallet.
- **Inventory.** Each side is placed with at most what the strategy holds of
  its token: it starts with ``base_amount`` and ``quote_amount`` and follows
  every payout.

``dry_run`` is true by default: it logs the ladders it would place and sends
nothing. A pass places and cancels at most two orders; each order holds
about 0.007 SOL of rent until it is cancelled.
"""
from decimal import Decimal
from typing import Any, Dict, List, Optional

from pydantic import Field, model_validator

from controllers.generic import meteora_pro_base as pro
from controllers.generic.meteora_pro_base import MAX_ORDER_TICKS, ZERO, align, ladder, ticks_for_pct
from hummingbot.core.data_type.common import TradeType


class MeteoraProLadderConfig(pro.MeteoraProConfigBase):
    controller_name: str = "meteora_pro_ladder"
    # What the strategy may place, in token units.
    base_amount: Decimal = Field(default=ZERO, ge=0)
    quote_amount: Decimal = Field(default=ZERO, ge=0)
    levels: int = Field(default=5, ge=1, le=MAX_ORDER_TICKS)
    base_per_level: Decimal = Field(default=Decimal("0.01"), gt=0, json_schema_extra={"is_updatable": True})
    quote_per_level: Decimal = Field(default=Decimal("1"), gt=0, json_schema_extra={"is_updatable": True})
    first_level_pct: Decimal = Field(default=Decimal("0.1"), ge=0, json_schema_extra={"is_updatable": True})
    level_step_pct: Decimal = Field(default=Decimal("0.1"), gt=0, json_schema_extra={"is_updatable": True})
    recenter_pct: Decimal = Field(default=Decimal("0.3"), gt=0, json_schema_extra={"is_updatable": True})
    max_order_age: float = Field(default=900.0, gt=0, json_schema_extra={"is_updatable": True})
    # Cancel both ladders and stop.
    stop: bool = Field(default=False, json_schema_extra={"is_updatable": True})

    @model_validator(mode="after")
    def validate_settings(self):
        if self.base_amount == 0 and self.quote_amount == 0:
            raise ValueError("set base_amount and/or quote_amount: what the ladders may place")
        return self


class MeteoraProLadder(pro.MeteoraProController):
    def __init__(self, config: MeteoraProLadderConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.held = {"base": config.base_amount, "quote": config.quote_amount}
        self.orders: Dict[str, Optional[Dict[str, Any]]] = {"ask": None, "bid": None}
        self.centre: Optional[int] = None
        self.placed_at = 0.0
        self.cycles = 0

    def ladders(self) -> Dict[str, List]:
        """Both ladders around the pool's tick, sized by what is held."""
        c, s = self.config, self.spacing
        step = max(s, align(ticks_for_pct(c.level_step_pct), s, up=True))
        gap = ticks_for_pct(c.first_level_pct)
        first_ask = max(align(self.tick + gap, s, up=True), align(self.tick + 1, s, up=True))
        first_bid = align(self.tick - gap, s, up=False)
        asks = ladder(first_ask, step, c.levels, up=True)
        bids = ladder(first_bid, step, c.levels, up=False)
        return {
            "ask": _sized(asks, c.base_per_level, self.held["base"]),
            "bid": _sized(bids, c.quote_per_level, self.held["quote"]),
        }

    async def _cancel_all(self) -> None:
        for side, order in self.orders.items():
            if order is not None:
                base, quote = await self.cancel(order)
                self.held["base"] += base
                self.held["quote"] += quote
                self.orders[side] = None

    async def work(self) -> None:
        c = self.config
        now = self.market_data_provider.time()
        if c.stop:
            await self._cancel_all()
            self.done = True
            self.note(f"Stopped. The strategy holds {self.held['base']} base and {self.held['quote']} quote")
            return
        live = any(self.orders.values())
        moved = self.centre is not None and abs(self.tick - self.centre) >= ticks_for_pct(c.recenter_pct)
        old = live and now - self.placed_at >= c.max_order_age
        if live and not (moved or old):
            return
        if live:
            self.note(f"Re-centring: tick {self.tick} is {self.tick - self.centre} ticks from {self.centre}"
                      if moved else f"Re-placing: the ladders are {now - self.placed_at:.0f}s old")
            await self._cancel_all()
            self.cycles += 1
        plan = self.ladders()
        for side, trade in (("ask", TradeType.SELL), ("bid", TradeType.BUY)):
            order = await self.place(trade, plan[side], f"{side} ladder")
            if order is not None:
                self.held["base" if side == "ask" else "quote"] -= order["placed"]
            self.orders[side] = order
        self.centre, self.placed_at = self.tick, now

    def status_lines(self) -> List[str]:
        lines = [f"Held outside orders: {self.held['base']} base, {self.held['quote']} quote; "
                 f"{self.cycles} re-centres"]
        for side, order in self.orders.items():
            if order is None:
                continue
            filled = self.filled_legs(order) if self.pool else []
            lines.append(
                f"{side}: {order['address']} {len(order['legs'])} ticks "
                f"{order['legs'][0][0]}..{order['legs'][-1][0]}, {len(filled)} passed by the price"
            )
        return lines

    def on_stop(self):
        live = [o["address"] for o in self.orders.values() if o is not None]
        if live and not self.config.dry_run:
            self.logger().warning(f"Stopped with orders {live} still resting: set stop: true first to cancel them")


def _sized(ticks: List[int], per_level: Decimal, held: Decimal) -> List:
    """``per_level`` on each tick while ``held`` lasts."""
    legs, left = [], held
    for tick in ticks:
        amount = min(per_level, left)
        if amount <= 0:
            break
        legs.append((tick, amount))
        left -= amount
    return legs
