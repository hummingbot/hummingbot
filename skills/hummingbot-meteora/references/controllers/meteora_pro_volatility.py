"""Meteora Pro Volatility: add a tight range while the volatility surcharge is high.

Install: ``skills/hummingbot-meteora/scripts/install_controller.py meteora_pro_volatility``
(it copies ``meteora_pro_base.py`` too).

A DLMM Pro pool's fee is a base fee plus a surcharge that grows with the
square of its volatility accumulator. The surcharge is paid to whoever is in
range when the swap happens. This controller reads the accumulator from the
pool each pass:

- **Core.** One range of ``core_width_pct`` either side of the price, funded
  with ``core_share_pct`` of what the strategy holds, always on.
- **Burst.** When the accumulator is at least ``enter_ratio`` of its maximum,
  the rest is added to the same position as a range of ``burst_width_pct``
  around the price, to earn the surcharge on the concentrated liquidity.
  It is removed (and its fees claimed) once the ratio is below
  ``exit_ratio`` or the price has left it.
- **Rebuild.** When the price leaves the core by ``out_of_range_pct``, the
  position is closed and opened again around the price, without swapping
  (one-sided when the strategy holds only one token: see the base's
  ``around``).

Volatility is also when a tight range loses most to price moves: keep the
burst small. ``dry_run`` is true by default.
"""
from decimal import Decimal
from typing import Any, Dict, List, Optional

from pydantic import Field, model_validator

from controllers.generic import meteora_pro_base as pro
from controllers.generic.meteora_pro_base import ZERO, align, ticks_for_pct


class MeteoraProVolatilityConfig(pro.MeteoraProConfigBase):
    controller_name: str = "meteora_pro_volatility"
    base_amount: Decimal = Field(default=ZERO, ge=0)
    quote_amount: Decimal = Field(default=ZERO, ge=0)
    core_width_pct: Decimal = Field(default=Decimal("2"), gt=0)
    core_share_pct: Decimal = Field(default=Decimal("60"), gt=0, lt=100)
    burst_width_pct: Decimal = Field(default=Decimal("0.2"), gt=0)
    enter_ratio: Decimal = Field(default=Decimal("0.3"), gt=0, le=1, json_schema_extra={"is_updatable": True})
    exit_ratio: Decimal = Field(default=Decimal("0.1"), ge=0, json_schema_extra={"is_updatable": True})
    out_of_range_pct: Decimal = Field(default=Decimal("0.5"), ge=0, json_schema_extra={"is_updatable": True})
    stop: bool = Field(default=False, json_schema_extra={"is_updatable": True})

    @model_validator(mode="after")
    def validate_settings(self):
        if self.base_amount == 0 or self.quote_amount == 0:
            raise ValueError("set both base_amount and quote_amount: the core is opened around the price")
        if self.exit_ratio >= self.enter_ratio:
            raise ValueError("exit_ratio must be below enter_ratio")
        return self


class MeteoraProVolatility(pro.MeteoraProController):
    def __init__(self, config: MeteoraProVolatilityConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.held = {"base": config.base_amount, "quote": config.quote_amount}
        self.position: Optional[Dict[str, Any]] = None
        self.burst: Optional[Dict[str, int]] = None
        self.bursts = 0

    @property
    def ratio(self) -> Decimal:
        top = self.pool["maxVolatilityAccumulator"]
        if not self.pool.get("dynamicFee") or not top:
            raise RuntimeError("this pool has no volatility surcharge: pick a pool with a dynamic fee")
        return Decimal(self.pool["volatilityAccumulator"]) / Decimal(top)

    def _range(self, pct: Decimal) -> tuple:
        half, s = ticks_for_pct(pct), self.spacing
        return align(self.tick - half, s, up=False), align(self.tick + half, s, up=True)

    async def _open_core(self) -> None:
        c = self.config
        share = c.core_share_pct / 100
        spot = self.around(ticks_for_pct(c.core_width_pct), self.held["base"] * share, self.held["quote"] * share,
                           ticks_for_pct(c.out_of_range_pct))
        opened = await self.open_ranges([spot], "core")
        if opened is None:
            raise RuntimeError(f"nothing to open the core with: the strategy holds {self.held}")
        if c.dry_run:
            opened["base"], opened["quote"] = spot["baseTokenAmount"], spot["quoteTokenAmount"]
        self.held["base"] -= opened["base"]
        self.held["quote"] -= opened["quote"]
        self.position = {**opened, "lower": spot["lowerTick"], "upper": spot["upperTick"], "bounds": spot["bounds"]}

    async def work(self) -> None:
        c = self.config
        ratio = self.ratio
        self.processed_data["volatility_ratio"] = ratio
        if c.stop:
            if self.position is not None:
                await self._close_all()
            self.done = True
            return
        if self.position is None:
            await self._open_core()
            return
        low, high = self.position["bounds"]
        if not low <= self.tick < high:
            self.note(f"Rebuilding: tick {self.tick} left the core")
            await self._close_all()
            await self._open_core()
            return
        if self.burst is None and ratio >= c.enter_ratio:
            lower, upper = self._range(c.burst_width_pct)
            self.note(f"Burst on: volatility at {ratio:.0%} of its maximum")
            added = await self.add_ranges(self.position["address"], [{
                "lowerTick": lower, "upperTick": upper,
                "baseTokenAmount": self.held["base"], "quoteTokenAmount": self.held["quote"]}], "burst")
            self.held["base"] -= added[0]
            self.held["quote"] -= added[1]
            self.burst = {"lower": lower, "upper": upper}
            self.bursts += 1
        elif self.burst is not None and (ratio < c.exit_ratio or not self.burst["lower"] <= self.tick < self.burst["upper"]):
            self.note(f"Burst off: volatility at {ratio:.0%}, tick {self.tick}")
            await self._remove_burst()

    async def _remove_burst(self) -> None:
        if not self.config.dry_run:
            info = await self.read_position(self.position["address"])
            slots = [r["index"] for r in info["ranges"]
                     if (r["lowerTick"], r["upperTick"]) == (self.burst["lower"], self.burst["upper"])]
            if slots:
                base, quote = await self.remove_ranges(self.position["address"], slots, "burst")
                self.held["base"] += base
                self.held["quote"] += quote
        else:
            self._dry(f"remove the burst range [{self.burst['lower']}, {self.burst['upper']})")
        self.burst = None

    async def _close_all(self) -> None:
        base, quote = await self.close(self.position["address"], "position")
        if self.config.dry_run:
            base, quote = self.position["base"], self.position["quote"]
        self.held["base"] += base
        self.held["quote"] += quote
        self.position, self.burst = None, None

    def status_lines(self) -> List[str]:
        lines = [f"Volatility {self.processed_data.get('volatility_ratio', ZERO):.0%} of its maximum "
                 f"(burst on at {self.config.enter_ratio:.0%}, off below {self.config.exit_ratio:.0%}); "
                 f"{self.bursts} bursts",
                 f"Held: {self.held['base']} base, {self.held['quote']} quote"]
        if self.position is not None:
            lines.append(f"Position {self.position['address']}: core [{self.position['lower']}, "
                         f"{self.position['upper']})" + (f", burst [{self.burst['lower']}, {self.burst['upper']})"
                                                         if self.burst else ""))
        return lines
