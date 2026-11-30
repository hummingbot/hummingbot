"""Meteora DAMM v2 Trending: a sample controller shipped in the hummingbot-meteora skill.

Install it by copying this file to ``controllers/generic/meteora_damm_trending.py``
(``skills/hummingbot-meteora/scripts/install_controller.py meteora_damm_trending``).

It provides liquidity to new or trending Meteora DAMM v2 pools. Every ``scan_interval``
it asks Meteora's data API for DAMM v2 pools ranked by ``rank_by`` (``pool_created_at``
for new pools, ``volume_1h`` or ``fee_tvl_ratio_24h`` for trending ones), keeps the ones
quoted in ``quote_token`` that pass the filters, and enters the best ones until it holds
``max_positions``. An entry swaps part of ``amount_quote_per_position`` into the pool's
base token and deposits both sides. A position is exited (liquidity removed, base swapped
back to the quote token) when it has been held ``hold_seconds``, when its value is down
``stop_loss_pct`` or up ``take_profit_pct`` on what went in, or when ``close_all`` is set.

``dry_run`` is true by default: the controller scans, reads each pool and logs the swap
and deposit it would make, and sends nothing.

How it differs from the other samples, and what that costs:

- It calls the Solana client directly (``amm_add_liquidity`` with a pool address,
  ``execute_swap`` by mint). The connector's own liquidity calls cannot name a DAMM v2
  pool, and there is no executor for DAMM v2. So these trades are not order executors:
  they do not appear in ``status`` executors, ``history`` or ``lphistory``. This
  controller's log and ``to_format_status`` are the record.
- Positions are remembered in memory only. After a restart the controller does not know
  about positions it opened before: find them with
  ``skills/hummingbot-meteora/scripts/positions.py <WALLET>`` and close them by hand.
- Stopping the bot does not close positions. Set ``close_all: true`` and wait for the
  exits before stopping.
- An entry deposits, and an exit sells, the wallet's whole balance of the pool's base
  token. Do not run it from a wallet that already holds tokens it may trade.
- New pools are where most of the losses are: a token can go to zero, and a pool's
  starting fee can be far above its later fee. The filters reduce this and do not remove
  it. Size positions as money you can lose.
"""
import time
from decimal import Decimal
from typing import Any, Dict, List, Optional

import aiohttp
from pydantic import Field

from hummingbot.core.data_type.common import MarketDict, TradeType
from hummingbot.core.utils.async_utils import safe_ensure_future
from hummingbot.strategy_v2.controllers import ControllerBase, ControllerConfigBase
from hummingbot.strategy_v2.models.executor_actions import ExecutorAction

DAMM_V2_API = "https://damm-v2.datapi.meteora.ag"
DEX, TRADING_TYPE = "meteora", "amm"
TX_CONFIRMED = 1


class MeteoraDammTrendingConfig(ControllerConfigBase):
    controller_name: str = "meteora_damm_trending"
    connector_name: str = Field(default="solana-mainnet-beta")
    # A market for the connector to start on; the controller trades the pools it finds.
    trading_pair: str = Field(default="SOL-USDC")
    # The token positions are funded in and measured in. Pools must have it as their quote.
    quote_token: str = Field(default="SOL")

    # Discovery
    rank_by: str = Field(default="volume_1h")  # pool_created_at, volume_1h, volume_24h, fee_tvl_ratio_24h, ...
    scan_interval: float = Field(default=300.0, gt=0)
    scan_size: int = Field(default=100, gt=0, le=200)
    min_tvl_usd: Decimal = Field(default=Decimal("20000"), ge=0, json_schema_extra={"is_updatable": True})
    min_volume_24h_usd: Decimal = Field(default=Decimal("50000"), ge=0, json_schema_extra={"is_updatable": True})
    min_fee_tvl_ratio_24h_pct: Decimal = Field(default=Decimal("1"), ge=0, json_schema_extra={"is_updatable": True})
    min_pool_age_minutes: Decimal = Field(default=Decimal("30"), ge=0, json_schema_extra={"is_updatable": True})
    max_pool_age_hours: Optional[Decimal] = Field(default=None, gt=0, json_schema_extra={"is_updatable": True})
    min_base_token_holders: int = Field(default=500, ge=0, json_schema_extra={"is_updatable": True})
    # Refuse a base token whose issuer can still freeze it in a wallet.
    require_freeze_authority_disabled: bool = Field(default=True)

    # Sizing
    max_positions: int = Field(default=3, ge=1, json_schema_extra={"is_updatable": True})
    amount_quote_per_position: Decimal = Field(gt=0, json_schema_extra={"is_updatable": True})
    slippage_pct: Decimal = Field(default=Decimal("1"), gt=0, json_schema_extra={"is_updatable": True})

    # Exit
    hold_seconds: float = Field(default=6 * 3600.0, gt=0, json_schema_extra={"is_updatable": True})
    stop_loss_pct: Decimal = Field(default=Decimal("20"), gt=0, json_schema_extra={"is_updatable": True})
    take_profit_pct: Optional[Decimal] = Field(default=None, gt=0, json_schema_extra={"is_updatable": True})
    position_refresh_interval: float = Field(default=60.0, gt=0)
    close_all: bool = Field(default=False, json_schema_extra={"is_updatable": True})

    # True logs what would be done and sends nothing.
    dry_run: bool = Field(default=True)

    def update_markets(self, markets: MarketDict) -> MarketDict:
        return markets.add_or_update(self.connector_name, self.trading_pair)


def passes(pool: Dict[str, Any], config: MeteoraDammTrendingConfig, quote_mint: str, now: float) -> Optional[str]:
    """Why ``pool`` (a row of Meteora's DAMM v2 API) is refused, or None when it passes."""
    base = pool["token_x"]
    age_minutes = Decimal(str((now * 1000 - pool["created_at"]) / 60_000))
    if pool["token_y"]["address"] != quote_mint:
        return f"not quoted in {config.quote_token}"
    if pool["is_blacklisted"]:
        return "blacklisted by Meteora"
    if config.require_freeze_authority_disabled and not base["freeze_authority_disabled"]:
        return "the base token's freeze authority is enabled"
    if base["holders"] < config.min_base_token_holders:
        return f"{base['holders']} holders"
    if Decimal(str(pool["tvl"])) < config.min_tvl_usd:
        return f"TVL ${pool['tvl']:,.0f}"
    if Decimal(str(pool["volume"]["24h"])) < config.min_volume_24h_usd:
        return f"24h volume ${pool['volume']['24h']:,.0f}"
    if Decimal(str(pool["fee_tvl_ratio"]["24h"])) < config.min_fee_tvl_ratio_24h_pct:
        return f"24h fee/TVL {pool['fee_tvl_ratio']['24h']:.3f}%"
    if age_minutes < config.min_pool_age_minutes:
        return f"{age_minutes:.0f} minutes old"
    if config.max_pool_age_hours is not None and age_minutes > config.max_pool_age_hours * 60:
        return f"{age_minutes / 60:.1f} hours old"
    return None


def split_budget(budget: Decimal, base_per_quote: Decimal, price: Decimal) -> tuple[Decimal, Decimal]:
    """``budget`` of the quote token split for a deposit that takes ``base_per_quote``
    base per unit of quote, at ``price`` quote per base: (quote to deposit, base to buy).
    The base bought costs the rest of the budget."""
    quote_deposit = budget / (1 + base_per_quote * price)
    return quote_deposit, base_per_quote * quote_deposit


class MeteoraDammTrending(ControllerBase):
    def __init__(self, config: MeteoraDammTrendingConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.quote_mint: Optional[str] = None
        #: Open positions by pool address.
        self.positions: Dict[str, Dict[str, Any]] = {}
        #: Pools not to enter again this session, with the reason.
        self.skipped: Dict[str, str] = {}
        #: The last scan's entries planned (dry run) and exits made, for the status.
        self.journal: List[str] = []
        self._scanned_at = 0.0
        self._refreshed_at = 0.0
        self._busy = False

    # --- the chain, through the connector's own client -------------------------------

    @property
    def connector(self):
        return self.market_data_provider.connectors[self.config.connector_name]

    @property
    def client(self):
        return self.connector._get_gateway_instance()

    def _note(self, line: str) -> None:
        self.logger().info(line)
        self.journal = [*self.journal[-19:], line]

    @staticmethod
    def _landed(answer: Dict[str, Any], what: str) -> Dict[str, Any]:
        if answer.get("status") != TX_CONFIRMED:
            raise RuntimeError(f"{what} did not confirm: {answer}")
        return answer

    async def _balance(self, mint: str) -> Decimal:
        held = await self.client.get_balances(self.connector.chain, self.connector.network, self.connector.address, [mint])
        return Decimal(str(held["balances"][mint]))

    async def _swap(self, base_mint: str, side: TradeType, amount: Decimal) -> Dict[str, Any]:
        answer = await self.client.execute_swap(
            network=self.connector.network,
            base_asset=base_mint,
            quote_asset=self.quote_mint,
            side=side,
            amount=amount,
            slippage_pct=self.config.slippage_pct,
            wallet_address=self.connector.address,
        )
        return self._landed(answer, f"{side.name} {amount} of {base_mint}")

    async def _plan(self, pool: Dict[str, Any]) -> Dict[str, Decimal]:
        """The swap and deposit an entry into ``pool`` makes, from the chain's price and
        the connector's own liquidity quote."""
        address = pool["address"]
        info = await self.client.pool_info(
            network=self.connector.network, pool_address=address, dex=DEX, trading_type=TRADING_TYPE
        )
        price = Decimal(str(info["price"]))
        budget = self.config.amount_quote_per_position
        # Quote-limited on purpose (far more base offered than the budget buys), so the
        # answer is the base the pool takes beside this much quote.
        quote = await self.client.amm_quote_liquidity(
            network=self.connector.network,
            pool_address=address,
            base_token_amount=float(budget / price * 1000),
            quote_token_amount=float(budget),
            dex=DEX,
            trading_type=TRADING_TYPE,
            slippage_pct=float(self.config.slippage_pct),
            wallet_address=self.connector.address,
        )
        base_per_quote = Decimal(str(quote["baseTokenAmount"])) / Decimal(str(quote["quoteTokenAmount"]))
        quote_deposit, base_to_buy = split_budget(budget, base_per_quote, price)
        return {"price": price, "quote_deposit": quote_deposit, "base_to_buy": base_to_buy}

    # --- entries and exits -----------------------------------------------------------

    async def _enter(self, pool: Dict[str, Any]) -> None:
        address, base_mint, name = pool["address"], pool["token_x"]["address"], pool["name"]
        plan = await self._plan(pool)
        summary = (
            f"{name} {address}: swap {self.config.quote_token} for {plan['base_to_buy']:.6f} base, deposit it with "
            f"{plan['quote_deposit']:.6f} {self.config.quote_token} (price {plan['price']:.10g})"
        )
        if self.config.dry_run:
            self.skipped[address] = "planned in dry run"
            self._note(f"DRY RUN would enter {summary}")
            return
        self._note(f"Entering {summary}")
        await self._swap(base_mint, TradeType.BUY, plan["base_to_buy"])
        try:
            answer = self._landed(await self.client.amm_add_liquidity(
                network=self.connector.network,
                wallet_address=self.connector.address,
                pool_address=address,
                base_token_amount=float(await self._balance(base_mint)),
                quote_token_amount=float(plan["quote_deposit"]),
                dex=DEX,
                trading_type=TRADING_TYPE,
                slippage_pct=float(self.config.slippage_pct),
            ), f"deposit into {address}")
        except Exception:
            # The base token was bought and not deposited: sell it back, then report.
            await self._swap(base_mint, TradeType.SELL, await self._balance(base_mint))
            raise
        self.positions[address] = {
            "name": name,
            "base_mint": base_mint,
            "position_address": answer["data"]["positionAddress"],
            "cost_quote": self.config.amount_quote_per_position,
            "opened_at": self.market_data_provider.time(),
            "value_quote": self.config.amount_quote_per_position,
        }
        self._note(f"Entered {name}: position {answer['data']['positionAddress']} (tx {answer['signature']})")

    async def _value(self, address: str, position: Dict[str, Any]) -> Decimal:
        """The position's liquidity in the quote token, at the pool's price."""
        info = await self.client.amm_position_info(
            network=self.connector.network, wallet_address=self.connector.address, pool_address=address, dex=DEX,
            trading_type=TRADING_TYPE,
        )
        rows = [row for row in info["positions"] if row["positionAddress"] == position["position_address"]]
        if not rows:
            raise RuntimeError(f"position {position['position_address']} is not in pool {address} any more")
        return Decimal(str(rows[0]["baseTokenAmount"])) * Decimal(str(info["price"])) + Decimal(
            str(rows[0]["quoteTokenAmount"])
        )

    async def _exit(self, address: str, reason: str) -> None:
        position = self.positions[address]
        self._note(f"Exiting {position['name']} {address}: {reason}")
        answer = self._landed(await self.client.amm_remove_liquidity(
            network=self.connector.network,
            wallet_address=self.connector.address,
            pool_address=address,
            percentage=100,
            dex=DEX,
            trading_type=TRADING_TYPE,
            position_address=position["position_address"],
        ), f"close of {position['position_address']}")
        del self.positions[address]
        self.skipped[address] = f"exited this session ({reason})"
        base = await self._balance(position["base_mint"])
        if base > 0:
            await self._swap(position["base_mint"], TradeType.SELL, base)
        self._note(f"Exited {position['name']} (tx {answer['signature']}), base swapped back")

    def _exit_reason(self, position: Dict[str, Any], now: float) -> Optional[str]:
        change_pct = (position["value_quote"] / position["cost_quote"] - 1) * 100
        if self.config.close_all:
            return "close_all is set"
        if now - position["opened_at"] >= self.config.hold_seconds:
            return f"held {self.config.hold_seconds:.0f}s"
        if change_pct <= -self.config.stop_loss_pct:
            return f"stop loss at {change_pct:.1f}%"
        if self.config.take_profit_pct is not None and change_pct >= self.config.take_profit_pct:
            return f"take profit at {change_pct:.1f}%"
        return None

    async def _scan(self) -> List[Dict[str, Any]]:
        """Pools ranked by ``rank_by`` that pass the filters and are not held or skipped."""
        params = {"page_size": str(self.config.scan_size), "sort_by": f"{self.config.rank_by}:desc"}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            async with session.get(f"{DAMM_V2_API}/pools", params=params) as response:
                body = await response.json()
        if "data" not in body:
            raise RuntimeError(f"Meteora's API refused the scan (rank_by {self.config.rank_by!r}): {body}")
        now = time.time()
        return [
            pool for pool in body["data"]
            if pool["address"] not in self.positions and pool["address"] not in self.skipped
            and passes(pool, self.config, self.quote_mint, now) is None
        ]

    async def _work(self) -> None:
        """One pass: value and exit what is held, then scan and enter."""
        now = self.market_data_provider.time()
        if self.quote_mint is None:
            found = await self.client.get_token(self.config.quote_token, self.connector.chain, self.connector.network)
            if "token" not in found:
                raise RuntimeError(found["error"])
            self.quote_mint = found["token"]["address"]
        if now - self._refreshed_at >= self.config.position_refresh_interval or self.config.close_all:
            self._refreshed_at = now
            for address, position in list(self.positions.items()):
                position["value_quote"] = await self._value(address, position)
                reason = self._exit_reason(position, now)
                if reason is not None:
                    await self._exit(address, reason)
        if self.config.close_all or now - self._scanned_at < self.config.scan_interval:
            return
        self._scanned_at = now
        candidates = await self._scan()
        self.processed_data["candidates"] = [f"{pool['name']} {pool['address']}" for pool in candidates]
        for pool in candidates[: max(0, self.config.max_positions - len(self.positions))]:
            try:
                await self._enter(pool)
            except Exception as error:
                self.skipped[pool["address"]] = f"entry failed: {error}"
                self.logger().error(f"Entry into {pool['name']} {pool['address']} failed: {error}", exc_info=True)

    async def _guarded_work(self) -> None:
        try:
            await self._work()
        except Exception as error:
            self.logger().error(f"Meteora DAMM v2 trending pass failed: {error}", exc_info=True)
        finally:
            self._busy = False

    async def update_processed_data(self):
        # A pass sends transactions and waits for them, so it runs beside the control
        # loop, one at a time.
        if not self._busy:
            self._busy = True
            safe_ensure_future(self._guarded_work())

    def determine_executor_actions(self) -> List[ExecutorAction]:
        return []

    def on_stop(self):
        for address, position in self.positions.items():
            self.logger().warning(
                f"Stopped with DAMM v2 position {position['position_address']} in {position['name']} {address} "
                "left open: it is not closed on stop"
            )

    def to_format_status(self) -> List[str]:
        mode = "DRY RUN, nothing is sent" if self.config.dry_run else "LIVE"
        lines = [
            f"Meteora DAMM v2 trending ({mode}): rank by {self.config.rank_by}, quote {self.config.quote_token}, "
            f"{len(self.positions)}/{self.config.max_positions} positions"
        ]
        for address, position in self.positions.items():
            change = (position["value_quote"] / position["cost_quote"] - 1) * 100
            lines.append(
                f"  {position['name']} {address}: position {position['position_address']} value "
                f"{position['value_quote']:.6f} {self.config.quote_token} ({change:+.1f}% on {position['cost_quote']})"
            )
        lines.extend(f"  {line}" for line in self.journal[-8:])
        return lines
