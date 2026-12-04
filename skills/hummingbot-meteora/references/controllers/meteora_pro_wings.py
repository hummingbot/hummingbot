"""Meteora Pro Wings: a liquidity range for fees, with limit orders outside it.

Install: ``skills/hummingbot-meteora/scripts/install_controller.py meteora_pro_wings``
(it copies ``meteora_pro_base.py`` too).

- **Core.** One range of ``core_width_pct`` either side of the price, funded
  with ``core_share_pct`` of what the strategy holds. It earns LP fees (90%
  of each swap's fee on most pools) while the price is inside it.
- **Wings.** What the core does not take rests as limit orders beyond its
  edges: base above the core as take-profit asks, quote below it as
  re-entry bids, ``wing_levels`` ticks each, ``wing_step_pct`` apart, the
  first ``wing_gap_pct`` beyond the edge. They earn the maker share (50%) of
  the fee on what they fill, at prices chosen in advance.
- **Rebuild.** When the price has left the core by ``out_of_range_pct``, the
  core is closed, both wings are cancelled (paying out their fills), and the
  core and wings are built again around the price with everything held. A
  core opened in range takes both tokens in the pool's ratio, so whatever is
  out of ratio goes to the wings. Nothing is swapped: after a run that sold
  (nearly) all of one token, the core is built one-sided on the other's
  side, twice as wide (quote below the price, base above), and is rebuilt
  once the price is its width plus ``out_of_range_pct`` away from it.

This replaces the classic reshaper's "ping pong" one-sided reopen: the exit
and re-entry orders are already resting when the price arrives.

``dry_run`` is true by default. A rebuild is up to five transactions: close,
two cancels, open, two places.
"""
from decimal import Decimal
from typing import Any, Dict, List, Optional

from pydantic import Field, model_validator

from controllers.generic import meteora_pro_base as pro
from controllers.generic.meteora_pro_base import MAX_ORDER_TICKS, ZERO, align, ladder, split, ticks_for_pct
from hummingbot.core.data_type.common import TradeType


class MeteoraProWingsConfig(pro.MeteoraProConfigBase):
    controller_name: str = "meteora_pro_wings"
    base_amount: Decimal = Field(default=ZERO, ge=0)
    quote_amount: Decimal = Field(default=ZERO, ge=0)
    core_width_pct: Decimal = Field(default=Decimal("1"), gt=0)
    core_share_pct: Decimal = Field(default=Decimal("70"), gt=0, le=100)
    wing_levels: int = Field(default=3, ge=1, le=MAX_ORDER_TICKS)
    wing_gap_pct: Decimal = Field(default=Decimal("0.2"), ge=0)
    wing_step_pct: Decimal = Field(default=Decimal("0.3"), gt=0)
    out_of_range_pct: Decimal = Field(default=Decimal("0.2"), ge=0, json_schema_extra={"is_updatable": True})
    # Close the core, cancel the wings and stop.
    stop: bool = Field(default=False, json_schema_extra={"is_updatable": True})

    @model_validator(mode="after")
    def validate_settings(self):
        if self.base_amount == 0 or self.quote_amount == 0:
            raise ValueError("set both base_amount and quote_amount: the core is opened around the price")
        return self


class MeteoraProWings(pro.MeteoraProController):
    def __init__(self, config: MeteoraProWingsConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.held = {"base": config.base_amount, "quote": config.quote_amount}
        self.core: Optional[Dict[str, Any]] = None
        self.wings: Dict[str, Optional[Dict[str, Any]]] = {"ask": None, "bid": None}
        self.rebuilds = 0

    async def _teardown(self) -> None:
        if self.core is not None:
            base, quote = await self.close(self.core["address"], "core")
            if self.config.dry_run:
                base, quote = self.core["base"], self.core["quote"]
            self.held["base"] += base
            self.held["quote"] += quote
            self.core = None
        for side, order in self.wings.items():
            if order is not None:
                base, quote = await self.cancel(order)
                self.held["base"] += base
                self.held["quote"] += quote
                self.wings[side] = None

    async def _build(self) -> None:
        c, s = self.config, self.spacing
        share = c.core_share_pct / 100
        spot = self.around(ticks_for_pct(c.core_width_pct), self.held["base"] * share, self.held["quote"] * share,
                           ticks_for_pct(c.out_of_range_pct))
        lower, upper = spot["lowerTick"], spot["upperTick"]
        core = await self.open_ranges([spot], "core")
        if core is None:
            raise RuntimeError(f"nothing to open the core with: the strategy holds {self.held}")
        if c.dry_run:
            core["base"], core["quote"] = spot["baseTokenAmount"], spot["quoteTokenAmount"]
        self.held["base"] -= core["base"]
        self.held["quote"] -= core["quote"]
        self.core = {**core, "lower": lower, "upper": upper, "bounds": spot["bounds"]}

        step = max(s, align(ticks_for_pct(c.wing_step_pct), s, up=True))
        gap = ticks_for_pct(c.wing_gap_pct)
        asks = ladder(align(upper + gap, s, up=True), step, c.wing_levels, up=True)
        bids = ladder(align(lower - gap, s, up=False), step, c.wing_levels, up=False)
        for side, trade, ticks, token in (("ask", TradeType.SELL, asks, "base"), ("bid", TradeType.BUY, bids, "quote")):
            amounts = split(self.held[token], [Decimal(1)] * len(ticks))
            order = await self.place(trade, list(zip(ticks, amounts)), f"{side} wing")
            if order is not None:
                self.held[token] -= order["placed"]
            self.wings[side] = order

    async def work(self) -> None:
        c = self.config
        if c.stop:
            await self._teardown()
            self.done = True
            self.note(f"Stopped. The strategy holds {self.held['base']} base and {self.held['quote']} quote")
            return
        if self.core is None:
            await self._build()
            return
        low, high = self.core["bounds"]
        if low <= self.tick < high:
            return
        self.note(f"Rebuilding: tick {self.tick} left the core [{self.core['lower']}, {self.core['upper']})")
        await self._teardown()
        self.rebuilds += 1
        await self._build()

    def status_lines(self) -> List[str]:
        lines = [f"Held: {self.held['base']} base, {self.held['quote']} quote; {self.rebuilds} rebuilds"]
        if self.core is not None:
            inside = self.core["lower"] <= self.tick < self.core["upper"] if self.pool else None
            lines.append(f"core {self.core['address']}: ticks [{self.core['lower']}, {self.core['upper']}), "
                         f"{'in range' if inside else 'out of range'}")
        for side, order in self.wings.items():
            if order is not None:
                lines.append(f"{side} wing {order['address']}: {order['placed']} on {len(order['legs'])} ticks, "
                             f"{len(self.filled_legs(order)) if self.pool else 0} passed by the price")
        return lines

    def on_stop(self):
        if self.core is not None and not self.config.dry_run:
            self.logger().warning(f"Stopped with core {self.core['address']} and wings open: set stop: true first")
