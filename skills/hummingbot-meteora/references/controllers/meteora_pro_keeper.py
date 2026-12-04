"""Meteora Pro Keeper: a bot key that looks after someone else's position as its delegate.

Install: ``skills/hummingbot-meteora/scripts/install_controller.py meteora_pro_keeper``
(it copies ``meteora_pro_base.py`` too).

The owner keeps the position's NFT and approves this bot's wallet as its
delegate with only the permissions it needs (``scripts/pro_owner.py``).
Everything a delegate withdraws or claims is paid to the owner's accounts, so
a stolen bot key can move the owner's tokens only back to the owner. The
keeper never holds the owner's funds and cannot close the position.

- **Harvest** (needs ``claim_fee``): claims the fees to the owner once they
  are worth ``claim_min_quote`` (in quote).
- **Exit** (needs ``remove``): withdraws every range to the owner when the
  price is below ``exit_below_price`` or above ``exit_above_price``, or has
  left the position's ranges by ``exit_out_of_range_pct``, and claims the
  fees left behind if it may. The position stays open and empty for the
  owner to close or refill. The keeper then stops.

``dry_run`` is true by default. The bot's wallet pays only network fees.
"""
from decimal import Decimal
from typing import List, Optional

from pydantic import Field

from controllers.generic import meteora_pro_base as pro
from controllers.generic.meteora_pro_base import ticks_for_pct

#: The delegate permission bit for claiming fees.
CLAIM_FEE = 4


class MeteoraProKeeperConfig(pro.MeteoraProConfigBase):
    controller_name: str = "meteora_pro_keeper"
    position_address: str
    owner_address: str
    claim_min_quote: Optional[Decimal] = Field(default=Decimal("1"), json_schema_extra={"is_updatable": True})
    exit_below_price: Optional[Decimal] = Field(default=None, json_schema_extra={"is_updatable": True})
    exit_above_price: Optional[Decimal] = Field(default=None, json_schema_extra={"is_updatable": True})
    exit_out_of_range_pct: Optional[Decimal] = Field(default=None, json_schema_extra={"is_updatable": True})
    refresh_interval: float = Field(default=30.0, gt=0)


class MeteoraProKeeper(pro.MeteoraProController):
    def __init__(self, config: MeteoraProKeeperConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.harvests = 0
        self.info: dict = {}

    async def work(self) -> None:
        c = self.config
        if self.wallet == c.owner_address:
            raise RuntimeError("the keeper runs on a delegate's wallet, not the owner's")
        self.info = info = await self.read_position(c.position_address)
        if info["poolAddress"] != c.pool_address:
            raise RuntimeError(f"position {c.position_address} is in pool {info['poolAddress']}")
        price = Decimal(str(self.pool["price"]))
        live = [r["index"] for r in info["ranges"] if Decimal(r["liquidity"]) > 0]
        why = None
        if c.exit_below_price is not None and price < c.exit_below_price:
            why = f"price {price} is below {c.exit_below_price}"
        elif c.exit_above_price is not None and price > c.exit_above_price:
            why = f"price {price} is above {c.exit_above_price}"
        elif c.exit_out_of_range_pct is not None:
            out = ticks_for_pct(c.exit_out_of_range_pct)
            if not (info["lowerBinId"] - out <= self.tick < info["upperBinId"] + out):
                why = f"tick {self.tick} left the ranges [{info['lowerBinId']}, {info['upperBinId']}) by {c.exit_out_of_range_pct}%"
        if why and live:
            self.note(f"Exit: {why}; withdrawing every range to the owner {c.owner_address}")
            await self.withdraw(c.position_address, live, "exit to the owner", owner=c.owner_address)
            if not c.dry_run:
                self.info = info = await self.read_position(c.position_address)
            # Withdrawing leaves the fees in the position: claim them too, when allowed.
            if info.get("delegatePermission", 0) & CLAIM_FEE and self.fees_value(info) > 0:
                await self.harvest(self.fees_value(info), "with the exit")
            self.done = True
            return
        value = self.fees_value(info)
        if c.claim_min_quote is not None and value >= c.claim_min_quote:
            await self.harvest(value, "")

    def fees_value(self, info: dict) -> Decimal:
        """The position's unclaimed fees, in quote at the pool's price."""
        return Decimal(str(info["baseFeeAmount"])) * Decimal(str(self.pool["price"])) + Decimal(str(info["quoteFeeAmount"]))

    async def harvest(self, value: Decimal, why: str) -> None:
        c = self.config
        self.note(f"Harvest{' ' + why if why else ''}: fees worth {value:.6g} quote; claiming to the owner")
        if c.dry_run:
            self._dry(f"claim the fees of {c.position_address} to {c.owner_address}")
        else:
            self.landed(await self.client.clmm_pro_collect(
                self.network, self.wallet, c.position_address, owner_address=c.owner_address,
            ), "harvest")
        self.harvests += 1

    def status_lines(self) -> List[str]:
        info = self.info
        if not info:
            return []
        return [
            f"Keeping {self.config.position_address} for {self.config.owner_address} "
            f"(delegate permissions {info.get('delegatePermission', 0):#07b})",
            f"Ranges [{info['lowerBinId']}, {info['upperBinId']}): {info['baseTokenAmount']} base, "
            f"{info['quoteTokenAmount']} quote; pending fees {info['baseFeeAmount']} base, "
            f"{info['quoteFeeAmount']} quote; {self.harvests} harvests",
        ]
