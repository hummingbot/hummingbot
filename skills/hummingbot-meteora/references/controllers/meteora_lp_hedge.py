"""Meteora LP Hedge: a sample controller shipped in the hummingbot-meteora skill.

Install it by copying this file to ``controllers/generic/meteora_lp_hedge.py``
(``skills/hummingbot-meteora/scripts/install_controller.py meteora_lp_hedge``).

It hedges the base-token exposure of the wallet's Meteora DLMM positions in one pool on
another venue, with order executors. Run it beside the controller that manages the
liquidity (for example ``meteora_lp_rebalancer``) by listing both controller configs in
the same ``v2_with_controllers`` script config. It opens no liquidity position itself.

Each ``exposure_refresh_interval`` it reads the positions from the chain and adds up the
base token they hold, unclaimed base fees included. The target hedge is that amount times
``hedge_ratio``. When the hedge it holds differs from the target by at least
``min_notional_size`` (in the hedge venue's quote), and ``cooldown_time`` has passed since
its last order, it sends one market order for the difference: a sell to hedge more, a buy
to hedge less.

- On a perpetual venue the hedge is a short position. The controller sets leverage and
  position mode at start; funding is paid or received on the short.
- On a spot venue the hedge is base token sold from inventory held there, so that
  inventory has to exist before the controller can sell it.

As the price rises through an LP range the position sells base and the hedge is bought
back; as it falls the position buys base and the hedge grows. The hedge removes most of
the price exposure and none of the cost of rebalancing it: every adjustment pays the
hedge venue's taker fee and spread.

If the positions cannot be read, no order is sent until they can be.
"""
from decimal import Decimal
from typing import List

from pydantic import Field

from hummingbot.core.data_type.common import MarketDict, PositionAction, PositionMode, TradeType
from hummingbot.strategy_v2.controllers import ControllerBase, ControllerConfigBase
from hummingbot.strategy_v2.executors.gateway_utils import parse_provider
from hummingbot.strategy_v2.executors.order_executor.data_types import ExecutionStrategy, OrderExecutorConfig
from hummingbot.strategy_v2.models.executor_actions import CreateExecutorAction, ExecutorAction


class MeteoraLPHedgeConfig(ControllerConfigBase):
    controller_name: str = "meteora_lp_hedge"

    # The liquidity being hedged: the connected wallet's positions in this pool.
    connector_name: str = Field(default="solana-mainnet-beta")
    lp_provider: str = Field(default="meteora_clmm")
    trading_pair: str
    pool_address: str

    # Where the hedge trades. A connector whose name contains "perpetual" is shorted;
    # any other is treated as spot, where base inventory is sold and bought back.
    hedge_connector_name: str
    hedge_trading_pair: str
    leverage: int = Field(default=5, ge=1)
    position_mode: PositionMode = Field(default=PositionMode.ONEWAY)

    # Share of the base exposure to hedge: 1 is fully hedged, 0.5 half.
    hedge_ratio: Decimal = Field(default=Decimal("1"), ge=0, le=1, json_schema_extra={"is_updatable": True})
    # Smallest adjustment worth an order, in the hedge pair's quote currency.
    min_notional_size: Decimal = Field(default=Decimal("10"), gt=0, json_schema_extra={"is_updatable": True})
    # Seconds between hedge orders.
    cooldown_time: float = Field(default=30.0, ge=0, json_schema_extra={"is_updatable": True})
    # Seconds between on-chain reads of the positions (a wallet scan, so keep it slow).
    exposure_refresh_interval: float = Field(default=30.0, gt=0)

    def update_markets(self, markets: MarketDict) -> MarketDict:
        markets = markets.add_or_update(self.connector_name, self.trading_pair)
        return markets.add_or_update(self.hedge_connector_name, self.hedge_trading_pair)


class MeteoraLPHedge(ControllerBase):
    def __init__(self, config: MeteoraLPHedgeConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.dex_name, self.trading_type = parse_provider(config.lp_provider)
        self.is_perp = "perpetual" in config.hedge_connector_name
        self._exposure_read_at = 0.0
        if self.is_perp:
            hedge = self.market_data_provider.get_connector(config.hedge_connector_name)
            hedge.set_leverage(leverage=config.leverage, trading_pair=config.hedge_trading_pair)
            hedge.set_position_mode(config.position_mode)

    async def read_exposure(self) -> tuple[Decimal, int]:
        """The base token the wallet's positions in the pool hold, fees included, and
        how many positions that is. Raises when the chain cannot be read."""
        connector = self.market_data_provider.connectors[self.config.connector_name]
        positions = await connector._get_gateway_instance().clmm_positions_owned(
            network=connector.network,
            chain=connector.chain,
            wallet_address=connector.address,
            dex=self.dex_name,
            trading_type=self.trading_type,
        )
        mine = [p for p in positions if p["poolAddress"] == self.config.pool_address]
        base = sum(Decimal(str(p["baseTokenAmount"])) + Decimal(str(p["baseFeeAmount"])) for p in mine)
        return Decimal(base), len(mine)

    @property
    def hedge_size(self) -> Decimal:
        """The hedge held now, in base token: the net sold on the hedge venue."""
        held = [
            position for position in self.positions_held
            if position.connector_name == self.config.hedge_connector_name
            and position.trading_pair == self.config.hedge_trading_pair
            and position.side == TradeType.SELL
        ]
        return held[0].amount if held else Decimal("0")

    @property
    def order_in_flight(self) -> bool:
        return any(executor.is_active for executor in self.executors_info)

    @property
    def last_order_timestamp(self) -> float:
        return self.executors_info[-1].timestamp if self.executors_info else 0.0

    async def update_processed_data(self):
        now = self.market_data_provider.time()
        if now - self._exposure_read_at >= self.config.exposure_refresh_interval:
            try:
                exposure, count = await self.read_exposure()
            except Exception as error:
                # No order goes out on a guess: the hedge waits for a good read.
                self.processed_data["exposure_known"] = False
                self.logger().error(f"Could not read the LP positions in {self.config.pool_address}: {error}")
                return
            self._exposure_read_at = now
            self.processed_data.update({"exposure": exposure, "positions": count, "exposure_known": True})
        if not self.processed_data.get("exposure_known"):
            return
        price = self.market_data_provider.get_price_by_type(
            self.config.hedge_connector_name, self.config.hedge_trading_pair
        )
        target = self.processed_data["exposure"] * self.config.hedge_ratio
        gap = target - self.hedge_size
        self.processed_data.update({
            "price": price,
            "target": target,
            "hedge": self.hedge_size,
            "gap": gap,
            "gap_quote": gap * price,
        })

    def determine_executor_actions(self) -> List[ExecutorAction]:
        data = self.processed_data
        if not data.get("exposure_known") or "gap" not in data or self.order_in_flight:
            return []
        if abs(data["gap_quote"]) < self.config.min_notional_size:
            return []
        if self.market_data_provider.time() < self.last_order_timestamp + self.config.cooldown_time:
            return []
        side = TradeType.SELL if data["gap"] > 0 else TradeType.BUY
        if self.is_perp:
            action = PositionAction.OPEN if side == TradeType.SELL else PositionAction.CLOSE
        else:
            action = PositionAction.NIL
        return [CreateExecutorAction(controller_id=self.config.id, executor_config=OrderExecutorConfig(
            timestamp=self.market_data_provider.time(),
            connector_name=self.config.hedge_connector_name,
            trading_pair=self.config.hedge_trading_pair,
            side=side,
            amount=abs(data["gap"]),
            price=data["price"],
            leverage=self.config.leverage if self.is_perp else 1,
            position_action=action,
            execution_strategy=ExecutionStrategy.MARKET,
        ))]

    def to_format_status(self) -> List[str]:
        data = self.processed_data
        venue = "perp short" if self.is_perp else "spot inventory sold"
        lines = [
            f"Meteora LP hedge: {self.config.trading_pair} pool {self.config.pool_address} hedged on "
            f"{self.config.hedge_connector_name} {self.config.hedge_trading_pair} ({venue})"
        ]
        if not data.get("exposure_known"):
            lines.append("LP exposure not read yet (or the last read failed): no hedge orders until it is")
            return lines
        lines.append(
            f"LP positions: {data['positions']}, base exposure {data['exposure']:.6f} "
            f"x hedge ratio {self.config.hedge_ratio} = target {data.get('target', Decimal('0')):.6f}"
        )
        if "gap" in data:
            lines.append(
                f"Hedge held {data['hedge']:.6f}, gap {data['gap']:.6f} ({data['gap_quote']:.2f} quote) "
                f"at {data['price']:.6f}; orders at or above {self.config.min_notional_size} quote"
            )
        return lines
