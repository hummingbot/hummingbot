"""Shared base of the skill's Meteora DLMM Pro sample controllers.

Not a controller: ``install_controller.py`` copies it to
``controllers/generic/meteora_pro_base.py`` with any ``meteora_pro_*``
controller, which imports it from there.

What it gives a controller:

- the Solana client the connector trades with, and one pass at a time beside
  the control loop (a pass sends transactions and waits for them);
- the pool read each pass, and tick arithmetic (a tick is 0.01%; ticks a
  position or an order uses are multiples of the pool's tick spacing);
- limit orders: place one side's ladder, see which ticks the price has passed,
  cancel (which pays out what is unfilled, what filled and the maker's share
  of fees, and closes the order). What an order rests and pays out is read
  at the pool's reserves, so the strategy's books count tokens, not the
  order's rent or network fees;
- positions of one or more ranges: open, add ranges, withdraw, remove ranges,
  close;
- ``dry_run``: every chain action is logged and not sent. Orders and positions
  are pretended so the triggers can be watched: a pretended cancel returns
  what was placed, as if nothing filled, and a pretended withdrawal nothing.

Rules every Pro controller keeps:

- Fills are not readable from an order account (it holds what was placed).
  A tick the pool's price has moved past is filled; what was paid is known
  only from the cancel's answer.
- A cancel is all of an order or nothing: one order per side is cancelled
  and placed again whole.
- An ask rests above the pool's tick and a bid at or below it. The price can
  move between a read and a send: a refused order is retried on the next
  pass, not in a loop.
- Never act on a failed read.
"""

import math
from decimal import ROUND_DOWN, Decimal
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pydantic import Field

from hummingbot.core.data_type.common import MarketDict, TradeType
from hummingbot.core.utils.async_utils import safe_ensure_future
from hummingbot.strategy_v2.controllers import ControllerBase, ControllerConfigBase
from hummingbot.strategy_v2.models.executor_actions import ExecutorAction

DEX = "meteora_pro"
TX_CONFIRMED = 1
ZERO = Decimal("0")
#: The most ticks one limit order rests on, and ranges one position holds.
MAX_ORDER_TICKS = 25
MAX_RANGES = 45
#: Below this share of what is held, a token cannot fund a range around the
#: price, and a range goes on the other token's side instead (see ``around``).
ONE_SIDED = Decimal("0.05")


class MeteoraProConfigBase(ControllerConfigBase):
    controller_type: str = "generic"
    connector_name: str = Field(default="solana-mainnet-beta")
    trading_pair: str
    pool_address: str
    slippage_pct: Decimal = Field(default=Decimal("1"), gt=0, json_schema_extra={"is_updatable": True})
    # Seconds between passes.
    refresh_interval: float = Field(default=15.0, gt=0)
    # True logs every action and sends nothing.
    dry_run: bool = Field(default=True)

    def update_markets(self, markets: MarketDict) -> MarketDict:
        return markets.add_or_update(self.connector_name, self.trading_pair)


def ticks_for_pct(pct: Decimal) -> int:
    """How many ticks (0.01% each) a move of ``pct`` percent is."""
    return round(math.log(1 + float(pct) / 100) / math.log(1.0001))


def align(tick: int, spacing: int, up: bool) -> int:
    """``tick`` on the pool's grid: the multiple of ``spacing`` at or above it
    (``up``) or at or below it."""
    return -((-tick) // spacing) * spacing if up else (tick // spacing) * spacing


def ladder(first: int, step: int, count: int, up: bool) -> List[int]:
    """``count`` ticks from ``first``, ``step`` apart, going up or down."""
    return [first + (i * step if up else -i * step) for i in range(count)]


def split(amount: Decimal, weights: Sequence[Decimal]) -> List[Decimal]:
    """``amount`` shared in proportion to ``weights``."""
    total = sum(weights)
    if total <= 0:
        return [ZERO for _ in weights]
    return [amount * w / total for w in weights]


class MeteoraProController(ControllerBase):
    """One pass every ``refresh_interval``: read the pool, then :meth:`work`."""

    def __init__(self, config: MeteoraProConfigBase, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.journal: List[str] = []
        self.pool: Dict[str, Any] = {}
        self.done = False
        self._busy = False
        self._read_at = 0.0
        self._dry_count = 0

    # --- the chain, through the connector's own client --------------------------

    @property
    def connector(self):
        return self.market_data_provider.connectors[self.config.connector_name]

    @property
    def client(self):
        return self.connector._get_gateway_instance()

    @property
    def network(self) -> str:
        return self.connector.network

    @property
    def wallet(self) -> str:
        return self.connector.address

    def note(self, line: str) -> None:
        self.logger().info(line)
        self.journal = [*self.journal[-29:], line]

    @staticmethod
    def landed(answer: Dict[str, Any], what: str) -> Dict[str, Any]:
        if answer.get("status") != TX_CONFIRMED:
            raise RuntimeError(f"{what} did not confirm: {answer}")
        return answer.get("data", {})

    def _dry(self, what: str) -> str:
        self._dry_count += 1
        self.note(f"DRY RUN would {what}")
        return f"dry-run-{self._dry_count}"

    async def read_pool(self) -> Dict[str, Any]:
        self.pool = await self.client.pool_info(
            network=self.network, pool_address=self.config.pool_address, dex=DEX, trading_type="clmm"
        )
        return self.pool

    @property
    def tick(self) -> int:
        return self.pool["activeBinId"]

    @property
    def spacing(self) -> int:
        return self.pool["binStep"]

    def trim(self, amount: Decimal, token: str) -> Decimal:
        """``amount`` of the pool's ``token`` (base or quote), rounded down to
        whole raw units: what the chain can move."""
        return Decimal(amount).quantize(Decimal(1).scaleb(-self.pool[f"{token}TokenDecimals"]), ROUND_DOWN)

    def around(self, half: int, base: Decimal, quote: Decimal, out: int) -> Dict[str, Any]:
        """Where to put a range for ``base`` and ``quote``: ``half`` ticks
        either side of the price. A range that holds the price needs both
        tokens, so when one of them is worth under 5% of the two, the range
        is ``2 * half`` wide on the side of the price that token funds
        instead: quote below the price, base above it. ``bounds`` is where
        the price may go before the range should be rebuilt: ``out`` ticks
        past a two-sided range; into a one-sided range freely (that is its
        fill), and away from it by its width plus ``out``."""
        s, t = self.spacing, self.tick
        base_value = base * Decimal(str(self.pool["price"]))
        total = base_value + quote
        if total <= 0:
            raise RuntimeError("nothing to put in a range: the strategy holds neither token")
        if base_value < total * ONE_SIDED:
            upper = align(t, s, up=False)
            lower = align(upper - 2 * half, s, up=False)
            base, bounds = ZERO, (lower - out, 2 * upper - lower + out)
        elif quote < total * ONE_SIDED:
            lower = align(t + 1, s, up=True)
            upper = align(lower + 2 * half, s, up=True)
            quote, bounds = ZERO, (2 * lower - upper - out, upper + out)
        else:
            lower, upper = align(t - half, s, up=False), align(t + half, s, up=True)
            bounds = (lower - out, upper + out)
        return {"lowerTick": lower, "upperTick": upper, "baseTokenAmount": base, "quoteTokenAmount": quote,
                "bounds": bounds}

    def price_at(self, tick: int) -> Decimal:
        """Quote per base at ``tick``, from the pool's price and tick."""
        return Decimal(str(self.pool["price"])) * Decimal("1.0001") ** (tick - self.tick)

    # --- limit orders -----------------------------------------------------------

    async def place(self, side: TradeType, legs: Sequence[Tuple[int, Decimal]], label: str) -> Optional[Dict[str, Any]]:
        """One order resting ``legs`` (tick, amount of the token it rests:
        base for an ask, quote for a bid). Ticks the price has already reached
        are dropped. Answers the order, or None when no leg is left."""
        token = "base" if side == TradeType.SELL else "quote"
        legs = [(t, self.trim(a, token)) for t, a in legs]
        if side == TradeType.SELL:
            legs = [(t, a) for t, a in legs if t > self.tick and a > 0]
        else:
            legs = [(t, a) for t, a in legs if t <= self.tick and a > 0]
        legs = sorted(legs)[:MAX_ORDER_TICKS]
        if not legs:
            return None
        placed = sum((a for _, a in legs), ZERO)
        what = (f"place {label}: {'ask' if side == TradeType.SELL else 'bid'} {placed} "
                f"{'base' if side == TradeType.SELL else 'quote'} on ticks {[t for t, _ in legs]}")
        order = {"side": side, "legs": legs, "placed": placed, "label": label}
        if self.config.dry_run:
            order["address"] = self._dry(what)
            return order
        self.note(what.capitalize())
        data = self.landed(await self.client.clmm_open_limit_order(
            self.network, self.wallet, self.config.pool_address, side,
            [{"tick": t, "amount": a} for t, a in legs], dex=DEX,
        ), f"{label} order")
        order["address"] = data["orderAddress"]
        # What the pool's reserves took (in whole raw units): what rests, without rent or fees.
        order["placed"] = Decimal(str(data["baseTokenDeposited" if side == TradeType.SELL else "quoteTokenDeposited"]))
        return order

    def filled_legs(self, order: Dict[str, Any]) -> List[Tuple[int, Decimal]]:
        """The legs the pool's price has moved past: filled in full."""
        if order["side"] == TradeType.SELL:
            return [(t, a) for t, a in order["legs"] if self.tick > t]
        return [(t, a) for t, a in order["legs"] if self.tick < t]

    async def cancel(self, order: Dict[str, Any]) -> Tuple[Decimal, Decimal]:
        """Cancel and close ``order``; answers what it paid out, ``(base,
        quote)``, read at the pool's reserves (its rent comes back to the
        wallet too, and is not counted)."""
        if self.config.dry_run:
            # Pretend nothing filled: what was placed comes back as it was.
            self._dry(f"cancel {order['label']} order {order['address']}")
            return (order["placed"], ZERO) if order["side"] == TradeType.SELL else (ZERO, order["placed"])
        data = self.landed(await self.client.clmm_cancel_limit_order(
            self.network, self.wallet, order["address"], dex=DEX,
        ), f"cancel of {order['label']} order")
        base = -Decimal(str(data["baseTokenDeposited"]))
        quote = -Decimal(str(data["quoteTokenDeposited"]))
        self.note(f"Cancelled {order['label']} order {order['address']}: paid {base} base, {quote} quote")
        return base, quote

    # --- positions --------------------------------------------------------------

    async def open_ranges(self, ranges: Sequence[Dict[str, Any]], label: str) -> Optional[Dict[str, Any]]:
        """A position of ``ranges`` (``lowerTick``, ``upperTick``,
        ``baseTokenAmount``, ``quoteTokenAmount``). Answers ``{address,
        base, quote}`` with what went in."""
        ranges = _trimmed(self, ranges)
        if not ranges:
            return None
        what = f"open {label}: {len(ranges)} ranges " + ", ".join(
            f"[{r['lowerTick']}, {r['upperTick']}) {r.get('baseTokenAmount', 0)}b/{r.get('quoteTokenAmount', 0)}q"
            for r in ranges
        )
        if self.config.dry_run:
            return {"address": self._dry(what), "base": ZERO, "quote": ZERO}
        self.note(what.capitalize())
        data = self.landed(await self.client.clmm_pro_open_position(
            self.network, self.wallet, self.config.pool_address, _plain(ranges),
            slippage_pct=float(self.config.slippage_pct), dex=DEX,
        ), label)
        self.note(f"Opened {label} {data['positionAddress']}")
        return {
            "address": data["positionAddress"],
            "base": Decimal(str(data["baseTokenDeposited"])),
            "quote": Decimal(str(data["quoteTokenDeposited"])),
        }

    async def add_ranges(self, position: str, ranges: Sequence[Dict[str, Any]], label: str,
                         owner: Optional[str] = None) -> Tuple[Decimal, Decimal]:
        """``ranges`` appended to ``position``; answers what went in."""
        ranges = _trimmed(self, ranges)
        if not ranges:
            return ZERO, ZERO
        what = f"add {label}: " + ", ".join(
            f"[{r['lowerTick']}, {r['upperTick']}) {r.get('baseTokenAmount', 0)}b/{r.get('quoteTokenAmount', 0)}q"
            for r in ranges
        )
        if self.config.dry_run:
            self._dry(what)
            return ZERO, ZERO
        self.note(what.capitalize())
        data = self.landed(await self.client.clmm_pro_add_ranges(
            self.network, self.wallet, position, _plain(ranges),
            slippage_pct=float(self.config.slippage_pct), dex=DEX, owner_address=owner,
        ), label)
        return Decimal(str(data["baseTokenDeposited"])), Decimal(str(data["quoteTokenDeposited"]))

    async def withdraw(self, position: str, slots: Sequence[int], label: str, percentage: Decimal = Decimal(100),
                       owner: Optional[str] = None) -> Tuple[Decimal, Decimal]:
        """``percentage`` of ``slots`` withdrawn; answers what came out."""
        if self.config.dry_run:
            self._dry(f"withdraw {percentage}% of slots {list(slots)} of {position} ({label})")
            return ZERO, ZERO
        data = self.landed(await self.client.clmm_pro_withdraw(
            self.network, self.wallet, position, list(slots), float(percentage), dex=DEX, owner_address=owner,
        ), label)
        out = -Decimal(str(data["baseTokenDeposited"])), -Decimal(str(data["quoteTokenDeposited"]))
        self.note(f"Withdrew {out[0]} base, {out[1]} quote from slots {list(slots)} ({label})")
        return out

    async def remove_ranges(self, position: str, slots: Sequence[int], label: str,
                            owner: Optional[str] = None) -> Tuple[Decimal, Decimal]:
        """``slots`` emptied (with the position's fees) and deleted."""
        if self.config.dry_run:
            self._dry(f"remove slots {list(slots)} of {position} ({label})")
            return ZERO, ZERO
        data = self.landed(await self.client.clmm_pro_remove_ranges(
            self.network, self.wallet, position, list(slots), dex=DEX, owner_address=owner,
        ), label)
        out = -Decimal(str(data["baseTokenDeposited"])), -Decimal(str(data["quoteTokenDeposited"]))
        self.note(f"Removed slots {list(slots)}: {out[0]} base, {out[1]} quote came out ({label})")
        return out

    async def collect(self, position: str, label: str) -> Tuple[Decimal, Decimal]:
        if self.config.dry_run:
            self._dry(f"collect the fees of {position} ({label})")
            return ZERO, ZERO
        data = self.landed(await self.client.clmm_collect_fees(
            network=self.network, wallet_address=self.wallet, position_address=position, dex=DEX,
            trading_type="clmm",
        ), label)
        return Decimal(str(data["baseFeeAmountCollected"])), Decimal(str(data["quoteFeeAmountCollected"]))

    async def close(self, position: str, label: str) -> Tuple[Decimal, Decimal]:
        """Close ``position``; answers what came out, fees included."""
        if self.config.dry_run:
            self._dry(f"close {position} ({label})")
            return ZERO, ZERO
        data = self.landed(await self.client.clmm_close_position(
            network=self.network, wallet_address=self.wallet, position_address=position, dex=DEX,
            trading_type="clmm", slippage_pct=float(self.config.slippage_pct),
        ), label)
        out = (
            Decimal(str(data["baseTokenAmountRemoved"])) + Decimal(str(data["baseFeeAmountCollected"])),
            Decimal(str(data["quoteTokenAmountRemoved"])) + Decimal(str(data["quoteFeeAmountCollected"])),
        )
        self.note(f"Closed {label} {position}: {out[0]} base, {out[1]} quote came out")
        return out

    async def read_position(self, address: str) -> Dict[str, Any]:
        return await self.client.clmm_position_info(
            network=self.network, position_address=address, dex=DEX, trading_type="clmm",
        )

    # --- the loop -----------------------------------------------------------------

    async def work(self) -> None:
        """One pass, with ``self.pool`` freshly read."""
        raise NotImplementedError

    async def _pass(self) -> None:
        try:
            await self.read_pool()
            await self.work()
        except Exception as error:
            self.logger().error(f"{self.config.controller_name} pass failed: {error}", exc_info=True)
            self.journal = [*self.journal[-29:], f"ERROR {error}"]
        finally:
            self._busy = False

    async def update_processed_data(self):
        now = self.market_data_provider.time()
        if self.done or self._busy or now - self._read_at < self.config.refresh_interval:
            return
        self._read_at = now
        self._busy = True
        safe_ensure_future(self._pass())

    def determine_executor_actions(self) -> List[ExecutorAction]:
        return []

    def status_lines(self) -> List[str]:
        return []

    def to_format_status(self) -> List[str]:
        mode = "DRY RUN, nothing is sent" if self.config.dry_run else "LIVE"
        lines = [f"{self.config.controller_name} on {self.config.trading_pair} ({mode}): pool {self.config.pool_address}"]
        if self.pool:
            lines.append(f"  Price {self.pool['price']:.6g}, tick {self.tick}, spacing {self.spacing}, "
                         f"fee {self.pool['feePct']:.4g}%")
        lines.extend(f"  {line}" for line in self.status_lines())
        lines.extend(f"  {line}" for line in self.journal[-8:])
        return lines


def _trimmed(self, ranges: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """``ranges`` with their amounts in whole raw units, the empty ones dropped."""
    out = []
    for r in ranges:
        b, q = self.trim(r.get("baseTokenAmount", ZERO), "base"), self.trim(r.get("quoteTokenAmount", ZERO), "quote")
        if b > 0 or q > 0:
            out.append({"lowerTick": r["lowerTick"], "upperTick": r["upperTick"], "baseTokenAmount": b, "quoteTokenAmount": q})
    return out


def _plain(ranges: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Ranges with their amounts as floats, as the client takes them."""
    return [
        {
            "lowerTick": r["lowerTick"], "upperTick": r["upperTick"],
            "baseTokenAmount": float(r.get("baseTokenAmount", 0)),
            "quoteTokenAmount": float(r.get("quoteTokenAmount", 0)),
        }
        for r in ranges
    ]
