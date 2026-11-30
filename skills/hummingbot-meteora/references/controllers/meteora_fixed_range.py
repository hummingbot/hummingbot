"""Meteora Fixed Range: a sample controller shipped in the hummingbot-meteora skill.

Install it by copying this file to ``controllers/generic/meteora_fixed_range.py``
(``skills/hummingbot-meteora/scripts/install_controller.py meteora_fixed_range``).

It opens one Meteora DLMM position between two fixed prices, once, and never re-places
it. Two uses:

- A resting range order. ``side`` BUY with quote only puts the range below the price: it
  sits on chain and converts to base as the price falls through it. ``side`` SELL with
  base only does the reverse above the price. With ``close_beyond_pct`` set, the position
  is closed once the price is that far past the range's far edge, which locks the fill
  in, and ``keep_position`` leaves the bought (or sold) tokens in the wallet.
- A static two-sided range. ``side`` RANGE with both tokens, held until the bot stops or
  the price goes ``close_beyond_pct`` past either edge.

The position is run by an LP executor. A DLMM open is at most 70 bins: check the range
against the pool with ``skills/hummingbot-meteora/scripts/check_config.py`` first.
"""
from decimal import Decimal
from typing import List, Optional

from pydantic import Field, model_validator

from hummingbot.core.data_type.common import MarketDict, TradeType
from hummingbot.strategy_v2.controllers import ControllerBase, ControllerConfigBase
from hummingbot.strategy_v2.executors.gateway_utils import parse_provider
from hummingbot.strategy_v2.executors.lp_executor.data_types import LPExecutorConfig
from hummingbot.strategy_v2.models.executor_actions import CreateExecutorAction, ExecutorAction


class MeteoraFixedRangeConfig(ControllerConfigBase):
    controller_name: str = "meteora_fixed_range"
    connector_name: str = Field(default="solana-mainnet-beta")
    lp_provider: str = Field(default="meteora_clmm")
    trading_pair: str
    pool_address: str
    # BUY is quote only below the price, SELL is base only above it, RANGE is both tokens.
    side: TradeType
    # The range, as prices (quote per base).
    lower_price: Decimal = Field(gt=0)
    upper_price: Decimal = Field(gt=0)
    base_amount: Decimal = Field(default=Decimal("0"), ge=0)
    quote_amount: Decimal = Field(default=Decimal("0"), ge=0)
    # Close once the price is this far (percent) past the far edge: below lower_price for
    # a BUY, above upper_price for a SELL, either for a RANGE. None never closes by price.
    close_beyond_pct: Optional[Decimal] = Field(default=None, ge=0)
    # True keeps the tokens the position ends with; False swaps the net change back.
    keep_position: bool = Field(default=True)
    # Starting slippage for the open and close, in percent.
    slippage_pct: Decimal = Field(default=Decimal("0.5"), gt=0)
    # DLMM liquidity shape: 0 Spot, 1 Curve, 2 BidAsk. None is Spot.
    strategy_type: Optional[int] = Field(default=None)
    position_refresh_interval: float = Field(default=10.0, gt=0)

    @model_validator(mode="after")
    def validate_range(self):
        if self.lower_price >= self.upper_price:
            raise ValueError(f"lower_price {self.lower_price} must be below upper_price {self.upper_price}")
        if self.strategy_type is not None and self.strategy_type not in (0, 1, 2):
            raise ValueError(f"strategy_type {self.strategy_type} is not 0 (Spot), 1 (Curve) or 2 (BidAsk)")
        if self.side == TradeType.BUY and (self.quote_amount <= 0 or self.base_amount != 0):
            raise ValueError("a BUY range is quote only: set quote_amount above 0 and base_amount to 0")
        if self.side == TradeType.SELL and (self.base_amount <= 0 or self.quote_amount != 0):
            raise ValueError("a SELL range is base only: set base_amount above 0 and quote_amount to 0")
        if self.side == TradeType.RANGE and (self.base_amount <= 0 or self.quote_amount <= 0):
            raise ValueError("a RANGE position takes both tokens: set base_amount and quote_amount above 0")
        return self

    def update_markets(self, markets: MarketDict) -> MarketDict:
        return markets.add_or_update(self.connector_name, self.trading_pair)


class MeteoraFixedRange(ControllerBase):
    def __init__(self, config: MeteoraFixedRangeConfig, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.config = config
        self.dex_name, self.trading_type = parse_provider(config.lp_provider)
        self.created = False

    async def update_processed_data(self):
        if self.created:
            return
        connector = self.market_data_provider.connectors[self.config.connector_name]
        pool = await connector.get_pool_info_by_address(self.config.pool_address, self.dex_name, self.trading_type)
        if pool is None:
            raise ValueError(f"No pool {self.config.pool_address} on {self.config.lp_provider}")
        self.processed_data = {"price": Decimal(str(pool.price))}

    def limit_prices(self) -> tuple[Optional[Decimal], Optional[Decimal]]:
        """The prices at which the executor closes the position: (lower, upper)."""
        beyond = self.config.close_beyond_pct
        if beyond is None:
            return None, None
        lower = self.config.lower_price * (1 - beyond / 100)
        upper = self.config.upper_price * (1 + beyond / 100)
        if self.config.side == TradeType.BUY:
            return lower, None
        if self.config.side == TradeType.SELL:
            return None, upper
        return lower, upper

    def check_side(self, price: Decimal) -> None:
        """Refuse a one-sided range the price has already crossed: it would not rest."""
        if self.config.side == TradeType.BUY and price < self.config.lower_price:
            raise ValueError(
                f"The pool price {price} is already below the BUY range "
                f"[{self.config.lower_price}, {self.config.upper_price}]: a quote-only range must sit at or below "
                "the price"
            )
        if self.config.side == TradeType.SELL and price > self.config.upper_price:
            raise ValueError(
                f"The pool price {price} is already above the SELL range "
                f"[{self.config.lower_price}, {self.config.upper_price}]: a base-only range must sit at or above "
                "the price"
            )

    def determine_executor_actions(self) -> List[ExecutorAction]:
        if self.created or "price" not in self.processed_data:
            return []
        self.check_side(self.processed_data["price"])
        lower_limit, upper_limit = self.limit_prices()
        self.created = True
        extra_params = None if self.config.strategy_type is None else {"strategyType": self.config.strategy_type}
        return [CreateExecutorAction(controller_id=self.config.id, executor_config=LPExecutorConfig(
            timestamp=self.market_data_provider.time(),
            connector_name=self.config.connector_name,
            lp_provider=self.config.lp_provider,
            pool_address=self.config.pool_address,
            trading_pair=self.config.trading_pair,
            side=self.config.side,
            lower_price=self.config.lower_price,
            upper_price=self.config.upper_price,
            base_amount=self.config.base_amount,
            quote_amount=self.config.quote_amount,
            lower_limit_price=lower_limit,
            upper_limit_price=upper_limit,
            slippage_pct=self.config.slippage_pct,
            position_refresh_interval=self.config.position_refresh_interval,
            extra_params=extra_params,
            keep_position=self.config.keep_position,
        ))]

    def to_format_status(self) -> List[str]:
        lower_limit, upper_limit = self.limit_prices()
        lines = [
            f"Meteora fixed range on {self.config.trading_pair}: {self.config.side.name} "
            f"[{self.config.lower_price}, {self.config.upper_price}], closes below {lower_limit} / above {upper_limit}"
        ]
        if not self.created:
            lines.append("Waiting for the pool price before opening")
        for executor in self.executors_info:
            info = executor.custom_info or {}
            lines.append(
                f"Executor {executor.id}: {info.get('state')} position {info.get('position_address')} "
                f"base {info.get('base_amount')} quote {info.get('quote_amount')} close type {executor.close_type}"
            )
        return lines
