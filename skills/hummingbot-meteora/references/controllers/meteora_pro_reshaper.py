"""Meteora Pro Reshaper: a liquidity shape built from ranges, re-centred in three transactions.

Install: ``skills/hummingbot-meteora/scripts/install_controller.py meteora_pro_reshaper``
(it copies ``meteora_pro_base.py`` too).

The DLMM Pro port of ``meteora_reshaper``. A classic DLMM reshape rewrites
every bin, which for a wide shape is dozens of transactions. A Pro position
holds up to 45 ranges, so a shape is a handful of ranges and a reshape edits
ranges, whatever the width:

- **Shape.** ``slices`` adjacent ranges of ``slice_width_pct`` each, centred
  on the price. ``shape`` weights them: ``spot`` evenly, ``curve`` more near
  the price, ``bid_ask`` more toward the edges. Slices above the price take
  base, slices below take quote, the slice holding the price takes both.
- **Reshape.** When the price is ``reshape_slices`` slices from the shape's
  centre (or has left it), everything is withdrawn, a new shape centred on
  the price is added to the same position, and the old ranges are deleted
  with their fees claimed: three transactions and no new position, NFT or
  rent. Nothing is swapped, so after a move the shape is weighted to the side
  the strategy now holds, as the classic reshaper's swapless rebalance is.

``dry_run`` is true by default: it logs each shape it would build.
"""
from decimal import Decimal
from typing import Any, Dict, List, Optional

from pydantic import Field, model_validator

from controllers.generic import meteora_pro_base as pro
from controllers.generic.meteora_pro_base import MAX_RANGES, ZERO, align, split, ticks_for_pct

SHAPES = ("spot", "curve", "bid_ask")


class MeteoraProReshaperConfig(pro.MeteoraProConfigBase):
    controller_name: str = "meteora_pro_reshaper"
    base_amount: Decimal = Field(default=ZERO, ge=0)
    quote_amount: Decimal = Field(default=ZERO, ge=0)
    # Take over this position (its ranges are replaced at the first reshape).
    position_address: Optional[str] = Field(default=None)
    slices: int = Field(default=6, ge=2, le=MAX_RANGES // 2)
    slice_width_pct: Decimal = Field(default=Decimal("0.4"), gt=0)
    shape: str = Field(default="curve", json_schema_extra={"is_updatable": True})
    reshape_slices: int = Field(default=2, ge=1, json_schema_extra={"is_updatable": True})
    # Close the position and stop.
    stop: bool = Field(default=False, json_schema_extra={"is_updatable": True})

    @model_validator(mode="after")
    def validate_settings(self):
        if self.shape not in SHAPES:
            raise ValueError(f"shape {self.shape!r} is not one of {', '.join(SHAPES)}")
        if self.position_address is None and self.base_amount == 0 and self.quote_amount == 0:
            raise ValueError("set base_amount and/or quote_amount, or position_address to take one over")
        return self


def weights(count: int, shape: str) -> List[Decimal]:
    """Each slice's weight, slice 0 lowest: by distance from the middle."""
    middle = (count - 1) / 2
    out = []
    for i in range(count):
        distance = Decimal(str(abs(i - middle) / max(middle, 1)))
        out.append(
            Decimal(1) if shape == "spot" else
            Decimal(2) - distance if shape == "curve" else
            Decimal(1) + distance
        )
    return out


def plan(tick: int, spacing: int, count: int, width: int, shape: str, base: Decimal, quote: Decimal) -> List[Dict[str, Any]]:
    """The shape's ranges around ``tick``, with ``base`` shared over the
    slices at or above the price and ``quote`` over those at or below it."""
    width = max(spacing, align(width, spacing, up=True))
    first = align(tick - width * count // 2, spacing, up=False)
    slices = [(first + i * width, first + (i + 1) * width) for i in range(count)]
    w = weights(count, shape)
    above = [i for i, (_, hi) in enumerate(slices) if hi > tick]
    below = [i for i, (lo, _) in enumerate(slices) if lo <= tick]
    base_of = dict(zip(above, split(base, [w[i] for i in above])))
    quote_of = dict(zip(below, split(quote, [w[i] for i in below])))
    # The slice holding the price takes both tokens or neither: one token
    # alone funds no liquidity there.
    for i in set(above) & set(below):
        if base_of.get(i, ZERO) <= 0 or quote_of.get(i, ZERO) <= 0:
            base_of[i] = quote_of[i] = ZERO
    return [
        {"lowerTick": lo, "upperTick": hi,
         "baseTokenAmount": base_of.get(i, ZERO), "quoteTokenAmount": quote_of.get(i, ZERO)}
        for i, (lo, hi) in enumerate(slices)
    ]


class MeteoraProReshaper(pro.MeteoraProController):
    def __init__(self, config: MeteoraProReshaperConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.held = {"base": config.base_amount, "quote": config.quote_amount}
        self.address: Optional[str] = config.position_address
        self.centre: Optional[int] = None
        self.bounds: Optional[tuple] = None
        self.reshapes = 0

    @property
    def width(self) -> int:
        return ticks_for_pct(self.config.slice_width_pct)

    def _shape(self) -> List[Dict[str, Any]]:
        c = self.config
        return plan(self.tick, self.spacing, c.slices, self.width, c.shape, self.held["base"], self.held["quote"])

    def _spent(self, base: Decimal, quote: Decimal) -> None:
        self.held["base"] -= base
        self.held["quote"] -= quote

    async def work(self) -> None:
        c = self.config
        if c.stop:
            if self.address is not None:
                base, quote = await self.close(self.address, "shape")
                self.held["base"] += base
                self.held["quote"] += quote
                self.address = None
            self.done = True
            self.note(f"Stopped. The strategy holds {self.held['base']} base and {self.held['quote']} quote")
            return
        if self.address is None:
            ranges = self._shape()
            opened = await self.open_ranges(ranges, f"{c.shape} shape")
            if opened is None:
                raise RuntimeError(f"nothing to open the shape with: the strategy holds {self.held}")
            self.address = opened["address"]
            self._spent(opened["base"], opened["quote"])
            self.centre, self.bounds = self.tick, (ranges[0]["lowerTick"], ranges[-1]["upperTick"])
            return
        if self.centre is None:
            # Taking over a position: its ranges are replaced at the first pass.
            await self._reshape("taking over the position")
            return
        moved = abs(self.tick - self.centre) >= c.reshape_slices * self.width
        outside = not (self.bounds[0] <= self.tick < self.bounds[1])
        if moved or outside:
            await self._reshape(f"tick {self.tick} is {self.tick - self.centre} ticks from the centre {self.centre}"
                                + (", outside the shape" if outside else ""))

    async def _reshape(self, why: str) -> None:
        c = self.config
        self.note(f"Reshaping: {why}")
        old: List[int] = []
        if not c.dry_run:
            info = await self.read_position(self.address)
            old = [r["index"] for r in info["ranges"]]
            if old:
                base, quote = await self.withdraw(self.address, old, "withdraw the old shape")
                self.held["base"] += base
                self.held["quote"] += quote
        ranges = self._shape()
        added = await self.add_ranges(self.address, ranges, f"{c.shape} shape")
        self._spent(*added)
        if old:
            # The old ranges are now the first slots: delete them, claiming the fees.
            base, quote = await self.remove_ranges(self.address, old, "delete the old shape")
            self.held["base"] += base
            self.held["quote"] += quote
        self.centre, self.bounds = self.tick, (ranges[0]["lowerTick"], ranges[-1]["upperTick"])
        self.reshapes += 1

    def status_lines(self) -> List[str]:
        lines = [f"Held outside the position: {self.held['base']} base, {self.held['quote']} quote; "
                 f"{self.reshapes} reshapes"]
        if self.address is not None and self.bounds is not None:
            lines.append(f"Position {self.address}: {self.config.slices} {self.config.shape} slices over "
                         f"ticks [{self.bounds[0]}, {self.bounds[1]}), centred on {self.centre}")
        return lines

    def on_stop(self):
        if self.address is not None and not self.config.dry_run:
            self.logger().warning(f"Stopped with position {self.address} open: set position_address to take it over")
