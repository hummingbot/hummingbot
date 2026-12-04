"""Meteora Pro Launch: provide liquidity while a pool's fee is high, leave as it decays.

Install: ``skills/hummingbot-meteora/scripts/install_controller.py meteora_pro_launch``
(it copies ``meteora_pro_base.py`` too).

Launch pools start with a fee as high as 99% that decays on a schedule, plus a
volatility surcharge; LPs keep most of it (80% on launch pools). This
controller watches one pool's fee (``feePct`` from the pool read: base fee
and surcharge, decayed to now) and:

- **enters** with one range of ``width_pct`` either side of the price once
  the fee is at least ``enter_fee_pct``;
- **exits** (closes the position) once the fee is below ``exit_fee_pct``,
  after ``max_hold`` seconds, or when the price has left the range by
  ``out_of_range_pct``;
- with ``reenter`` false (the default) it stops after the first exit.

This is the riskiest of the Pro samples: new tokens, one-sided flow, and a
range that can end up all in the token that fell. Size it as a loss you
accept. It never locks liquidity. ``dry_run`` is true by default.
"""
from decimal import Decimal
from typing import Any, Dict, List, Optional

from pydantic import Field, model_validator

from controllers.generic import meteora_pro_base as pro
from controllers.generic.meteora_pro_base import ZERO, ticks_for_pct


class MeteoraProLaunchConfig(pro.MeteoraProConfigBase):
    controller_name: str = "meteora_pro_launch"
    base_amount: Decimal = Field(default=ZERO, ge=0)
    quote_amount: Decimal = Field(default=ZERO, ge=0)
    width_pct: Decimal = Field(default=Decimal("5"), gt=0)
    enter_fee_pct: Decimal = Field(default=Decimal("2"), gt=0, json_schema_extra={"is_updatable": True})
    exit_fee_pct: Decimal = Field(default=Decimal("0.5"), ge=0, json_schema_extra={"is_updatable": True})
    max_hold: float = Field(default=3600.0, gt=0, json_schema_extra={"is_updatable": True})
    out_of_range_pct: Decimal = Field(default=Decimal("2"), ge=0, json_schema_extra={"is_updatable": True})
    reenter: bool = Field(default=False, json_schema_extra={"is_updatable": True})
    stop: bool = Field(default=False, json_schema_extra={"is_updatable": True})

    @model_validator(mode="after")
    def validate_settings(self):
        if self.base_amount == 0 and self.quote_amount == 0:
            raise ValueError("set base_amount and/or quote_amount")
        if self.exit_fee_pct >= self.enter_fee_pct:
            raise ValueError("exit_fee_pct must be below enter_fee_pct")
        return self


class MeteoraProLaunch(pro.MeteoraProController):
    def __init__(self, config: MeteoraProLaunchConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.held = {"base": config.base_amount, "quote": config.quote_amount}
        self.position: Optional[Dict[str, Any]] = None
        self.entered_at = 0.0
        self.trips: List[str] = []

    async def _exit(self, why: str) -> None:
        p = self.position
        base, quote = await self.close(p["address"], "launch position")
        if self.config.dry_run:
            base, quote = p["base"], p["quote"]
        self.held["base"] += base
        self.held["quote"] += quote
        line = (f"exit after {self.market_data_provider.time() - self.entered_at:.0f}s ({why}): "
                f"entered at fee {p['fee']:.4g}%, left at {self.pool['feePct']:.4g}%")
        self.trips = [*self.trips[-4:], line]
        self.note(line)
        self.position = None
        if not self.config.reenter:
            self.done = True

    async def work(self) -> None:
        c = self.config
        fee = Decimal(str(self.pool["feePct"]))
        now = self.market_data_provider.time()
        if c.stop:
            if self.position is not None:
                await self._exit("stop is set")
            self.done = True
            return
        if self.position is None:
            if fee < c.enter_fee_pct:
                return
            spot = self.around(ticks_for_pct(c.width_pct), self.held["base"], self.held["quote"],
                               ticks_for_pct(c.out_of_range_pct))
            self.note(f"Entering: fee {fee:.4g}% is at least {c.enter_fee_pct}%")
            opened = await self.open_ranges([spot], "launch position")
            if opened is None:
                raise RuntimeError(f"nothing to enter with: the strategy holds {self.held}")
            if c.dry_run:
                opened["base"], opened["quote"] = spot["baseTokenAmount"], spot["quoteTokenAmount"]
            self.held["base"] -= opened["base"]
            self.held["quote"] -= opened["quote"]
            self.position = {**opened, "lower": spot["lowerTick"], "upper": spot["upperTick"],
                             "bounds": spot["bounds"], "fee": fee}
            self.entered_at = now
            return
        p = self.position
        if fee < c.exit_fee_pct:
            await self._exit(f"fee {fee:.4g}% fell below {c.exit_fee_pct}%")
        elif now - self.entered_at >= c.max_hold:
            await self._exit(f"held {c.max_hold:.0f}s")
        elif not p["bounds"][0] <= self.tick < p["bounds"][1]:
            await self._exit(f"tick {self.tick} left [{p['lower']}, {p['upper']})")

    def status_lines(self) -> List[str]:
        lines = [f"Watching for fee >= {self.config.enter_fee_pct}%; exit below {self.config.exit_fee_pct}%",
                 f"Held: {self.held['base']} base, {self.held['quote']} quote"]
        if self.position is not None:
            lines.append(f"In position {self.position['address']} since fee {self.position['fee']:.4g}%, "
                         f"ticks [{self.position['lower']}, {self.position['upper']})")
        return lines + self.trips[-3:]
