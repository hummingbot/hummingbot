from __future__ import annotations

import asyncio
import math
from decimal import ROUND_DOWN, Decimal
from typing import Any, Dict, List, Optional, Tuple, Union

from bidict import bidict

from hummingbot.connector.derivative.parcl_v4_perpetual import (
    parcl_v4_perpetual_constants as CONSTANTS,
    parcl_v4_perpetual_utils as utils,
    parcl_v4_perpetual_web_utils as web_utils,
)
from hummingbot.connector.derivative.parcl_v4_perpetual.parcl_v4_perpetual_api_order_book_data_source import (
    ParclV4PerpetualAPIOrderBookDataSource,
)
from hummingbot.connector.derivative.parcl_v4_perpetual.parcl_v4_perpetual_auth import ParclV4PerpetualAuth
from hummingbot.connector.derivative.parcl_v4_perpetual.parcl_v4_perpetual_user_stream_data_source import (
    ParclV4PerpetualAPIUserStreamDataSource,
)
from hummingbot.connector.derivative.position import Position
from hummingbot.connector.perpetual_derivative_py_base import PerpetualDerivativePyBase
from hummingbot.connector.trading_rule import TradingRule
from hummingbot.connector.utils import combine_to_hb_trading_pair
from hummingbot.core.api_throttler.data_types import RateLimit
from hummingbot.core.data_type.common import OrderType, PositionAction, PositionMode, PositionSide, TradeType
from hummingbot.core.data_type.in_flight_order import InFlightOrder, OrderState, OrderUpdate, TradeUpdate
from hummingbot.core.data_type.order_book_tracker_data_source import OrderBookTrackerDataSource
from hummingbot.core.data_type.trade_fee import TokenAmount, TradeFeeBase, TradeFeeSchema
from hummingbot.core.data_type.user_stream_tracker_data_source import UserStreamTrackerDataSource
from hummingbot.core.utils.estimate_fee import build_perpetual_trade_fee
from hummingbot.core.web_assistant.web_assistants_factory import WebAssistantsFactory


class ParclV4PerpetualDerivative(PerpetualDerivativePyBase):
    """
    Hummingbot perpetual derivative connector for Parcl V4.

    Communicates directly with the Parcl V4 validator API (`/v1/*` and `/v1/ws`)
    using local Ed25519 Agent Key signing (`POST /v1/tx`).
    """

    web_utils = web_utils

    SHORT_POLL_INTERVAL = 5.0
    LONG_POLL_INTERVAL = 120.0

    def __init__(
        self,
        balance_asset_limit: Optional[Dict[str, Dict[str, Decimal]]] = None,
        rate_limits_share_pct: Decimal = Decimal("100"),
        parcl_v4_perpetual_account_id: Union[int, str] = "",
        parcl_v4_perpetual_agent_private_key: str = "",
        trading_pairs: Optional[List[str]] = None,
        trading_required: bool = True,
        domain: str = CONSTANTS.DEFAULT_DOMAIN,
    ) -> None:
        cleaned_account_id = str(parcl_v4_perpetual_account_id).strip() if parcl_v4_perpetual_account_id is not None else ""
        self._account_id = int(cleaned_account_id) if cleaned_account_id else 0
        self._agent_private_key = parcl_v4_perpetual_agent_private_key or ""
        self._trading_required = trading_required
        self._trading_pairs = trading_pairs or []
        self._domain = domain

        # Dynamic market metadata cache keyed by Hummingbot trading_pair (e.g. 'NYC-USDC')
        self._market_info_cache: Dict[str, Dict[str, Any]] = {}
        # Optional user-configured per-pair leverage intent (>0 sets explicit `leverage` on PlaceOrder)
        self._pair_leverage: Dict[str, int] = {}
        # Optional user-configured per-pair margin mode ("Cross" or "Isolated")
        self._pair_margin_mode: Dict[str, str] = {}
        # Validator chain_id & capabilities verified via GET /v1/node/info before signing
        self._chain_id_verified: bool = False
        self._node_capabilities: Dict[str, Any] = {}
        # Exchange order_id (str) -> Hummingbot client_order_id mapping
        self._exchange_order_id_to_client_id: Dict[str, str] = {}
        # Live fee tier schedule from GET /v1/fee-tiers, per-pair assetClass, and 30d volume
        self._fee_tiers: List[Dict[str, Any]] = []
        self._pair_asset_class: Dict[str, str] = {}
        self._fee_tier_volume_30d: int = 0
        # Per-pair position open timestamp (seconds) & baseline settled cumulativeFunding (USDC)
        self._position_opened_at: Dict[str, float] = {}
        self._position_oracle_price: Dict[str, Decimal] = {}
        self._position_cumulative_funding: Dict[str, Tuple[float, Decimal]] = {}

        super().__init__(balance_asset_limit, rate_limits_share_pct)

    @property
    def name(self) -> str:
        return self._domain

    @property
    def authenticator(self) -> Optional[ParclV4PerpetualAuth]:
        if not self._agent_private_key:
            return None
        return ParclV4PerpetualAuth(
            agent_private_key=self._agent_private_key,
            chain_id=web_utils.chain_id_for_domain(self._domain),
        )

    @property
    def rate_limits_rules(self) -> List[RateLimit]:
        return CONSTANTS.RATE_LIMITS

    @property
    def domain(self) -> str:
        return self._domain

    @property
    def client_order_id_max_length(self) -> int:
        return CONSTANTS.MAX_ORDER_ID_LEN

    @property
    def client_order_id_prefix(self) -> str:
        return CONSTANTS.BROKER_ID

    @property
    def trading_rules_request_path(self) -> str:
        return CONSTANTS.MARKETS_PATH_URL

    @property
    def trading_pairs_request_path(self) -> str:
        return CONSTANTS.MARKETS_PATH_URL

    @property
    def check_network_request_path(self) -> str:
        return CONSTANTS.NODE_INFO_PATH_URL

    @property
    def trading_pairs(self) -> List[str]:
        return self._trading_pairs

    @property
    def is_cancel_request_in_exchange_synchronous(self) -> bool:
        return True

    @property
    def is_trading_required(self) -> bool:
        return self._trading_required

    @property
    def funding_fee_poll_interval(self) -> int:
        return CONSTANTS.FUNDING_FEE_POLL_INTERVAL

    def supported_order_types(self) -> List[OrderType]:
        return [OrderType.LIMIT, OrderType.LIMIT_MAKER, OrderType.MARKET]

    def supported_position_modes(self) -> List[PositionMode]:
        # Parcl V4 maintains a single net position per (account_id, market_id)
        return [PositionMode.ONEWAY]

    def get_buy_collateral_token(self, trading_pair: str) -> str:
        return CONSTANTS.QUOTE_ASSET

    def get_sell_collateral_token(self, trading_pair: str) -> str:
        return CONSTANTS.QUOTE_ASSET

    def get_cached_market_info(self, trading_pair: str) -> Optional[Dict[str, Any]]:
        return self._market_info_cache.get(trading_pair)

    def update_cached_oracle_from_ws(self, trading_pair: str, raw_message: Dict[str, Any]) -> None:
        """Keep cached oracle price and validity window fresh on WS `oraclePriceUpdate`."""
        info = self._market_info_cache.get(trading_pair)
        if info is None:
            return
        if "price" in raw_message:
            info["oraclePrice"] = str(raw_message["price"])
            info["lastOraclePrice"] = str(raw_message["price"])
        if "valid_until" in raw_message:
            info["oracleValidUntil"] = int(raw_message["valid_until"])
            info["oracleStatus"] = CONSTANTS.ORACLE_STATUS_ACTIVE

    def _is_request_exception_related_to_time_synchronizer(self, request_exception: Exception) -> bool:
        error_msg = str(request_exception).lower()
        return "timestamp" in error_msg or "nonce" in error_msg

    def _is_order_not_found_during_status_update_error(self, status_update_exception: Exception) -> bool:
        return "not found" in str(status_update_exception).lower()

    def _is_order_not_found_during_cancelation_error(self, cancelation_exception: Exception) -> bool:
        msg = str(cancelation_exception).lower()
        return "not found" in msg or "already canceled" in msg or "unknown order" in msg

    def _create_web_assistants_factory(self) -> WebAssistantsFactory:
        return web_utils.build_api_factory(
            throttler=self._throttler,
            time_synchronizer=self._time_synchronizer,
            domain=self._domain,
            auth=self._auth,
        )

    def _create_order_book_data_source(self) -> OrderBookTrackerDataSource:
        return ParclV4PerpetualAPIOrderBookDataSource(
            trading_pairs=self._trading_pairs,
            connector=self,
            api_factory=self._web_assistants_factory,
            domain=self._domain,
        )

    def _create_user_stream_data_source(self) -> UserStreamTrackerDataSource:
        return ParclV4PerpetualAPIUserStreamDataSource(
            auth=self._auth,
            account_id=self._account_id,
            api_factory=self._web_assistants_factory,
            domain=self._domain,
        )

    def _get_fee(
        self,
        base_currency: str,
        quote_currency: str,
        order_type: OrderType,
        order_side: TradeType,
        position_action: PositionAction,
        amount: Decimal,
        price: Decimal = Decimal("NaN"),
        is_maker: Optional[bool] = None,
    ) -> TradeFeeBase:
        is_maker = is_maker if is_maker is not None else (order_type is OrderType.LIMIT_MAKER)
        if self._fee_tiers:
            trading_pair = combine_to_hb_trading_pair(base=base_currency, quote=quote_currency)
            asset_class = self._pair_asset_class.get(trading_pair)
            if asset_class is None:
                market_info = self._market_info_cache.get(trading_pair) or {}
                asset_class = str(market_info.get("assetClass") or market_info.get("asset_class") or "RealEstate")
            tier = utils.select_fee_tier(
                self._fee_tiers,
                asset_class=asset_class,
                fee_tier_volume_30d=self._fee_tier_volume_30d,
            )
            if tier is not None:
                maker_bps = Decimal(str(tier.get("maker_fee_bps", tier.get("makerFeeBps", 0))))
                taker_bps = Decimal(str(tier.get("taker_fee_bps", tier.get("takerFeeBps", 0))))
                maker_pct = maker_bps / CONSTANTS.BPS_SCALE
                taker_pct = taker_bps / CONSTANTS.BPS_SCALE
                fee_schema = TradeFeeSchema(
                    percent_fee_token=CONSTANTS.QUOTE_ASSET,
                    maker_percent_fee_decimal=maker_pct,
                    taker_percent_fee_decimal=taker_pct,
                )
                return TradeFeeBase.new_perpetual_fee(
                    fee_schema=fee_schema,
                    position_action=position_action,
                    percent=maker_pct if is_maker else taker_pct,
                    percent_token=CONSTANTS.QUOTE_ASSET,
                )

        return build_perpetual_trade_fee(
            self.name,
            is_maker,
            position_action=position_action,
            base_currency=base_currency,
            quote_currency=quote_currency,
            order_type=order_type,
            order_side=order_side,
            amount=amount,
            price=price,
        )

    async def _update_trading_fees(self) -> None:
        """
        Fetch the live volume-tiered fee schedule from `GET /v1/fee-tiers`
        so `_get_fee` reflects the account's active maker/taker tier (including
        negative maker rebates).
        """
        response = await self._api_get(
            path_url=CONSTANTS.FEE_TIERS_PATH_URL,
            limit_id=CONSTANTS.FEE_TIERS_PATH_URL,
        )
        if isinstance(response, dict):
            tiers = response.get("tiers", [])
        elif isinstance(response, list):
            tiers = response
        else:
            tiers = []
        self._fee_tiers = [dict(tier) for tier in tiers if isinstance(tier, dict)]

    def _safe_current_timestamp(self) -> float:
        ts = self.current_timestamp
        if ts is None or math.isnan(ts):
            return self._time()
        return float(ts)

    def _initialize_trading_pair_symbols_from_exchange_info(self, exchange_info: Any) -> None:
        markets = exchange_info if isinstance(exchange_info, list) else exchange_info.get("markets", [])
        id_to_pair, _ = utils.build_market_mappings(markets)
        mapping = bidict({str(market_id): pair for market_id, pair in id_to_pair.items()})
        self._set_trading_pair_symbol_map(mapping)

        for market in markets:
            if not utils.is_exchange_information_valid(market):
                continue
            market_id = int(market["marketId"])
            pair = id_to_pair.get(market_id)
            if pair is not None:
                self._market_info_cache[pair] = dict(market)
                asset_class = market.get("assetClass") or market.get("asset_class")
                if asset_class:
                    self._pair_asset_class[pair] = str(asset_class)

    async def _format_trading_rules(self, exchange_info_dict: Any) -> List[TradingRule]:
        markets = exchange_info_dict if isinstance(exchange_info_dict, list) else exchange_info_dict.get("markets", [])
        id_to_pair, _ = utils.build_market_mappings(markets)
        rules: List[TradingRule] = []

        for market in markets:
            if not utils.is_exchange_information_valid(market):
                continue
            market_id = int(market["marketId"])
            trading_pair = id_to_pair.get(market_id)
            if trading_pair is None:
                continue
            self._market_info_cache[trading_pair] = dict(market)
            asset_class = market.get("assetClass") or market.get("asset_class")
            if asset_class:
                self._pair_asset_class[trading_pair] = str(asset_class)

            tick_size = utils.unscale_price(market.get("tickSize", "1000000"))
            min_size_increment = Decimal("1") / CONSTANTS.SIZE_SCALE
            rules.append(
                TradingRule(
                    trading_pair=trading_pair,
                    min_order_size=min_size_increment,
                    min_price_increment=tick_size,
                    min_base_amount_increment=min_size_increment,
                    min_notional_size=Decimal("1"),
                    buy_order_collateral_token=CONSTANTS.QUOTE_ASSET,
                    sell_order_collateral_token=CONSTANTS.QUOTE_ASSET,
                )
            )
        return rules

    async def _get_last_traded_price(self, trading_pair: str) -> float:
        prices = await self.get_last_traded_prices([trading_pair])
        return prices.get(trading_pair, 0.0)

    async def get_last_traded_prices(self, trading_pairs: List[str]) -> Dict[str, float]:
        raw_markets = await self._api_get(
            path_url=CONSTANTS.MARKETS_PATH_URL,
            limit_id=CONSTANTS.MARKETS_PATH_URL,
        )
        markets = raw_markets if isinstance(raw_markets, list) else raw_markets.get("markets", [])
        id_to_pair, _ = utils.build_market_mappings(markets)
        prices: Dict[str, float] = {}
        wanted = set(trading_pairs)
        for market in markets:
            if not utils.is_exchange_information_valid(market):
                continue
            pair = id_to_pair.get(int(market["marketId"]))
            if pair is None:
                continue
            self._market_info_cache[pair] = dict(market)
            asset_class = market.get("assetClass") or market.get("asset_class")
            if asset_class:
                self._pair_asset_class[pair] = str(asset_class)
            if not wanted or pair in wanted:
                raw_price = market.get("markPrice") or market.get("oraclePrice") or "0"
                prices[pair] = float(utils.unscale_price(raw_price))
        return prices

    async def ensure_chain_id_verified(self) -> None:
        """
        Verify `GET /v1/node/info` `chain_id` matches our pinned domain chain ID
        before signing any transaction (fail-closed).
        """
        if self._chain_id_verified:
            return
        rest_assistant = await self._web_assistants_factory.get_rest_assistant()
        node_info = await web_utils.verify_node_chain_id(rest_assistant, domain=self._domain)
        self._node_capabilities = dict(node_info.get("capabilities") or {})
        self._chain_id_verified = True

    def check_oracle_health_for_order(
        self,
        trading_pair: str,
        position_action: PositionAction = PositionAction.OPEN,
        reduce_only: bool = False,
        now_sec: Optional[int] = None,
    ) -> None:
        """
        Fail-closed oracle health gate prior to submitting orders.

        - Opening orders (`position_action != PositionAction.CLOSE` and `not reduce_only`)
          strictly require cached market metadata with `oracleStatus == "Active"`,
          positive `oraclePrice`, and unexpired `oracleValidUntil`.
        - Reduce-only / closing orders are permitted during `Stale` oracle windows so
          traders can still unwind risk, but are blocked when the oracle is `Halted`.
        """
        market_info = self._market_info_cache.get(trading_pair)
        is_closing = reduce_only or position_action == PositionAction.CLOSE

        if is_closing:
            if market_info and market_info.get("oracleStatus") == CONSTANTS.ORACLE_STATUS_HALTED:
                raise ValueError(
                    f"Order blocked for {trading_pair}: oracleStatus is 'Halted'."
                )
            return

        healthy, reason = utils.is_oracle_healthy(market_info, now_sec=now_sec)
        if not healthy:
            raise ValueError(
                f"Opening order blocked (fail-closed) for {trading_pair}: {reason}"
            )

    def build_place_order_transaction(
        self,
        market_id: int,
        trade_type: TradeType,
        order_type: OrderType,
        amount: Decimal,
        price: Decimal = Decimal("0"),
        position_action: PositionAction = PositionAction.OPEN,
        trading_pair: Optional[str] = None,
        reduce_only: Optional[bool] = None,
        post_only: Optional[bool] = None,
        time_in_force: Optional[str] = None,
        margin_mode: Optional[str] = None,
        leverage: Optional[int] = None,
        max_slippage_bps: Optional[int] = None,
        clamp_to_price_band: bool = True,
    ) -> Dict[str, Any]:
        """
        Build the exact Parcl V4 `PlaceOrder` transaction variant.

        Important protocol invariant:
            Defaulted non-null fields (`margin_mode`, `leverage`) MUST be omitted
            when unset — sending `null` causes HTTP 400 during transaction parsing.
        """
        market_info = self._market_info_cache.get(trading_pair) if trading_pair else None
        is_market_order = order_type == OrderType.MARKET

        resolved_reduce_only = (
            bool(reduce_only)
            if reduce_only is not None
            else (position_action == PositionAction.CLOSE)
        )
        resolved_post_only = (
            bool(post_only)
            if post_only is not None
            else (order_type == OrderType.LIMIT_MAKER)
        )
        if is_market_order:
            resolved_post_only = False

        resolved_tif = time_in_force or ("IOC" if is_market_order else "GTC")

        if is_market_order:
            scaled_price = 0
            parcl_order_type = "Market"
        else:
            parcl_order_type = "Limit"
            tick_size_int = int(market_info["tickSize"]) if market_info and market_info.get("tickSize") else None
            effective_price = Decimal(str(price))
            if clamp_to_price_band and market_info is not None:
                oracle_price = utils.unscale_price(market_info.get("oraclePrice", "0"))
                band_bps = int(market_info.get("priceBandBps", 0))
                tick_dec = utils.unscale_price(tick_size_int) if tick_size_int else None
                if oracle_price > Decimal("0") and band_bps > 0:
                    effective_price = utils.clamp_price_to_band(
                        price=effective_price,
                        oracle_price=oracle_price,
                        price_band_bps=band_bps,
                        tick_size=tick_dec,
                    )
            scaled_price = utils.scale_price_to_int(
                effective_price,
                tick_size_int=tick_size_int,
                rounding=ROUND_DOWN,
            )

        scaled_size = utils.scale_size_to_int(Decimal(str(amount)), rounding=ROUND_DOWN)
        if scaled_size <= 0:
            raise ValueError(f"Order size rounds to 0 base units: {amount}")

        place_order_body: Dict[str, Any] = {
            "account_id": int(self._account_id),
            "market_id": int(market_id),
            "side": "Long" if trade_type == TradeType.BUY else "Short",
            "order_type": parcl_order_type,
            "price": scaled_price,
            "size": scaled_size,
            "trigger_price": None,
            "reduce_only": resolved_reduce_only,
            "post_only": resolved_post_only,
            "time_in_force": resolved_tif,
            "take_profit": None,
            "stop_loss": None,
        }

        if max_slippage_bps is not None:
            place_order_body["max_slippage_bps"] = int(max_slippage_bps)

        # Omit `margin_mode` when using default "Cross", EXCEPT when explicitly
        # requested as "Isolated" or the market enforces `isolatedOnly: true`.
        effective_margin_mode = margin_mode
        if effective_margin_mode is None and trading_pair:
            effective_margin_mode = self._pair_margin_mode.get(trading_pair)
        if effective_margin_mode is None and market_info and market_info.get("isolatedOnly"):
            effective_margin_mode = "Isolated"
        if effective_margin_mode is not None and effective_margin_mode != "Cross":
            place_order_body["margin_mode"] = effective_margin_mode

        # Omit `leverage` when unset or 0 (market max default). Never send null.
        effective_leverage = leverage
        if effective_leverage is None and trading_pair:
            effective_leverage = self._pair_leverage.get(trading_pair)
        if effective_leverage is not None and int(effective_leverage) > 0:
            place_order_body["leverage"] = int(effective_leverage)

        return {"PlaceOrder": place_order_body}

    def build_cancel_order_transaction(self, exchange_order_id: str) -> Dict[str, Any]:
        return {
            "CancelOrder": {
                "order_id": int(exchange_order_id),
            }
        }

    def build_cancel_all_orders_transaction(
        self,
        market_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        return {
            "CancelAllOrders": {
                "account_id": int(self._account_id),
                "market_id": int(market_id) if market_id is not None else None,
            }
        }

    @staticmethod
    def parse_tx_execution_response(response: Dict[str, Any]) -> Dict[str, Any]:
        """
        Parse a Parcl V4 `TxExecutionResponse` from `POST /v1/tx`.

        Handles both camelCase wire fields (`finalizedHeight`, `errorCode`,
        `retryAfterMs`) emitted by the Rust validator and snake_case aliases
        (`finalized_height`, `error_code`, `retry_after_ms`).
        """
        status = response.get("status", CONSTANTS.TX_STATUS_FAILED)
        finalized_height = response.get("finalizedHeight", response.get("finalized_height"))
        tx_hash = response.get("hash", "")
        error = response.get("error")
        error_code = response.get("errorCode", response.get("error_code"))
        retry_after_ms = response.get("retryAfterMs", response.get("retry_after_ms"))
        events = response.get("events") or []

        order_placed_events: List[Dict[str, Any]] = []
        order_canceled_events: List[Dict[str, Any]] = []
        fill_events: List[Dict[str, Any]] = []

        for event in events:
            if not isinstance(event, dict):
                continue
            if "OrderPlaced" in event:
                order_placed_events.append(event["OrderPlaced"])
            elif "OrderCanceled" in event:
                order_canceled_events.append(event["OrderCanceled"])
            elif "Fill" in event:
                fill_events.append(event["Fill"])

        return {
            "status": status,
            "finalized_height": finalized_height,
            "hash": tx_hash,
            "error": error,
            "error_code": error_code,
            "retry_after_ms": retry_after_ms,
            "order_placed": order_placed_events,
            "order_canceled": order_canceled_events,
            "fills": fill_events,
            "raw_events": events,
        }

    async def _submit_signed_transaction(self, transaction: Dict[str, Any]) -> Dict[str, Any]:
        if self._auth is None:
            raise RuntimeError("Cannot submit transaction without an agent_private_key configured.")
        await self.ensure_chain_id_verified()
        return await self._api_post(
            path_url=CONSTANTS.TX_PATH_URL,
            data=transaction,
            is_auth_required=True,
            limit_id=CONSTANTS.TX_PATH_URL,
        )

    async def _place_order(
        self,
        order_id: str,
        trading_pair: str,
        amount: Decimal,
        trade_type: TradeType,
        order_type: OrderType,
        price: Decimal,
        position_action: PositionAction = PositionAction.NIL,
        **kwargs,
    ) -> Tuple[str, float]:
        # Fail-closed oracle check before signing/submitting any opening order
        self.check_oracle_health_for_order(
            trading_pair=trading_pair,
            position_action=position_action,
            reduce_only=bool(kwargs.get("reduce_only", position_action == PositionAction.CLOSE)),
        )

        market_id_str = await self.exchange_symbol_associated_to_pair(trading_pair=trading_pair)
        tx = self.build_place_order_transaction(
            market_id=int(market_id_str),
            trade_type=trade_type,
            order_type=order_type,
            amount=amount,
            price=price,
            position_action=position_action,
            trading_pair=trading_pair,
            reduce_only=kwargs.get("reduce_only"),
            post_only=kwargs.get("post_only"),
            time_in_force=kwargs.get("time_in_force"),
            margin_mode=kwargs.get("margin_mode"),
            leverage=kwargs.get("leverage"),
            max_slippage_bps=kwargs.get("max_slippage_bps"),
        )
        raw_response = await self._submit_signed_transaction(tx)
        parsed = self.parse_tx_execution_response(raw_response)

        if parsed["status"] != CONSTANTS.TX_STATUS_SUCCESS:
            code_suffix = f" ({parsed['error_code']})" if parsed["error_code"] else ""
            raise IOError(
                f"Parcl V4 PlaceOrder failed{code_suffix}: {parsed['error'] or parsed['status']}"
            )

        transact_time = self._safe_current_timestamp()
        exchange_order_id = ""
        if parsed["order_placed"]:
            exchange_order_id = str(parsed["order_placed"][0]["order_id"])
        elif parsed["fills"]:
            # Immediate fill (e.g. Market / crossing IOC) without resting OrderPlaced event
            first_fill = parsed["fills"][0]
            if int(first_fill.get("taker_account_id", -1)) == self._account_id:
                exchange_order_id = str(first_fill["taker_order_id"])
            else:
                exchange_order_id = str(first_fill["maker_order_id"])
        else:
            exchange_order_id = parsed["hash"]

        if exchange_order_id:
            self._exchange_order_id_to_client_id[exchange_order_id] = order_id
            tracked = self._order_tracker.all_fillable_orders.get(order_id)
            if tracked is not None and tracked.exchange_order_id is None:
                tracked.update_exchange_order_id(exchange_order_id)

        # Immediately emit fill updates for any synchronous fills in the finalized block
        for fill in parsed["fills"]:
            self._process_fill_event(fill, tx_hash=parsed["hash"], fallback_client_order_id=order_id)

        return exchange_order_id, transact_time

    async def _place_cancel(self, order_id: str, tracked_order: InFlightOrder) -> bool:
        exchange_order_id = await tracked_order.get_exchange_order_id()
        tx = self.build_cancel_order_transaction(exchange_order_id)
        raw_response = await self._submit_signed_transaction(tx)
        parsed = self.parse_tx_execution_response(raw_response)

        if parsed["status"] != CONSTANTS.TX_STATUS_SUCCESS:
            error_msg = parsed["error"] or parsed["status"]
            if self._is_order_not_found_during_cancelation_error(Exception(str(error_msg))):
                return True
            raise IOError(f"Parcl V4 CancelOrder failed: {error_msg}")

        return True

    async def _update_balances(self) -> None:
        if not self._account_id:
            return
        account_data = await self._api_get(
            path_url=CONSTANTS.ACCOUNT_PATH_URL.format(account_id=self._account_id),
            limit_id=CONSTANTS.ACCOUNT_PATH_URL,
        )
        total_usdc = utils.unscale_usdc(account_data.get("collateral", "0"))
        avail_usdc = utils.unscale_usdc(account_data.get("availableCollateral", "0"))

        self._account_balances.clear()
        self._account_available_balances.clear()
        self._account_balances[CONSTANTS.QUOTE_ASSET] = total_usdc
        self._account_available_balances[CONSTANTS.QUOTE_ASSET] = avail_usdc

        if account_data.get("prclBalance") is not None:
            prcl_bal = utils.unscale_usdc(account_data["prclBalance"])
            self._account_balances["PRCL"] = prcl_bal
            self._account_available_balances["PRCL"] = prcl_bal

        self._fee_tier_volume_30d = int(
            account_data.get("feeTierVolume30d")
            if account_data.get("feeTierVolume30d") is not None
            else (account_data.get("volume30d") or 0)
        )

    @staticmethod
    def _timestamp_to_seconds(raw_ts: Any) -> float:
        ts_val = float(raw_ts)
        return ts_val / 1000.0 if ts_val > 1e12 else ts_val

    async def _update_positions(self) -> None:
        if not self._account_id:
            return
        positions_data = await self._api_get(
            path_url=CONSTANTS.ACCOUNT_POSITIONS_PATH_URL.format(account_id=self._account_id),
            limit_id=CONSTANTS.ACCOUNT_POSITIONS_PATH_URL,
        )
        active_keys = set()
        active_pairs = set()
        for raw_pos in positions_data:
            market_id = str(raw_pos["marketId"])
            try:
                trading_pair = await self.trading_pair_associated_to_exchange_symbol(symbol=market_id)
            except KeyError:
                continue

            size = utils.unscale_size(raw_pos.get("size", "0"))
            if size == Decimal("0"):
                continue

            side_str = str(raw_pos.get("side", "Long"))
            position_side = PositionSide.LONG if side_str == "Long" else PositionSide.SHORT
            signed_amount = size if position_side == PositionSide.LONG else -size
            entry_price = utils.unscale_price(raw_pos.get("entryPrice", "0"))
            unrealized_pnl = utils.unscale_usdc(raw_pos.get("unrealizedPnl", "0"))
            leverage = Decimal(str(raw_pos.get("leverage") or self._default_max_leverage(trading_pair)))

            pos_key = self._perpetual_trading.position_key(trading_pair, position_side)
            active_keys.add(pos_key)
            active_pairs.add(trading_pair)
            if raw_pos.get("openedAt") is not None:
                opened_at_sec = self._timestamp_to_seconds(raw_pos["openedAt"])
                self._position_opened_at[trading_pair] = opened_at_sec
            else:
                opened_at_sec = 0.0
            if raw_pos.get("lastOraclePrice") is not None:
                self._position_oracle_price[trading_pair] = utils.unscale_price(raw_pos["lastOraclePrice"])
            if raw_pos.get("cumulativeFunding") is not None:
                cum_funding = utils.unscale_usdc(raw_pos["cumulativeFunding"])
                prev_baseline = self._position_cumulative_funding.get(trading_pair)
                if prev_baseline is None or prev_baseline[0] != opened_at_sec:
                    self._position_cumulative_funding[trading_pair] = (opened_at_sec, cum_funding)
            self._perpetual_trading.set_position(
                pos_key,
                Position(
                    trading_pair=trading_pair,
                    position_side=position_side,
                    unrealized_pnl=unrealized_pnl,
                    entry_price=entry_price,
                    amount=signed_amount,
                    leverage=leverage,
                ),
            )

        # Remove any stale positions that are now flat
        for existing_key in list(self._perpetual_trading.account_positions.keys()):
            if existing_key not in active_keys:
                self._perpetual_trading.remove_position(existing_key)
        for pair in list(self._position_opened_at.keys()):
            if pair not in active_pairs:
                self._position_opened_at.pop(pair, None)
                self._position_oracle_price.pop(pair, None)
                self._position_cumulative_funding.pop(pair, None)

    def _default_max_leverage(self, trading_pair: str) -> int:
        info = self._market_info_cache.get(trading_pair) or {}
        imr_bps = int(info.get("initialMarginRatioBps", 1000))
        return max(1, 10000 // imr_bps) if imr_bps > 0 else 10

    async def _all_trade_updates_for_order(self, order: InFlightOrder) -> List[TradeUpdate]:
        """
        Recover fills for `order` via `GET /v1/markets/{market_id}/trades` when
        WebSocket fill events were missed during a disconnect.

        Uses the exact same deterministic `trade_id` helper as live tx/WS fills
        so Hummingbot's `InFlightOrder.order_fills` deduplicates any overlapping
        fills cleanly.
        """
        exchange_order_id = order.exchange_order_id
        if not exchange_order_id:
            try:
                exchange_order_id = await order.get_exchange_order_id()
            except asyncio.TimeoutError:
                return []
        if not exchange_order_id:
            return []

        market_id = await self.exchange_symbol_associated_to_pair(trading_pair=order.trading_pair)
        raw_trades = await self._api_get(
            path_url=CONSTANTS.TRADES_PATH_URL.format(market_id=market_id),
            limit_id=CONSTANTS.TRADES_PATH_URL,
        )
        trades_list = (
            raw_trades
            if isinstance(raw_trades, list)
            else (raw_trades.get("trades", []) if isinstance(raw_trades, dict) else [])
        )

        target_id = str(exchange_order_id)
        trade_updates: List[TradeUpdate] = []
        for fill in trades_list:
            if not isinstance(fill, dict):
                continue
            taker_oid = fill.get("taker_order_id", fill.get("takerOrderId"))
            maker_oid = fill.get("maker_order_id", fill.get("makerOrderId"))
            if taker_oid is not None and str(taker_oid) == target_id:
                is_maker = False
                raw_fee = fill.get("taker_fee", fill.get("takerFee", 0))
            elif maker_oid is not None and str(maker_oid) == target_id:
                is_maker = True
                raw_fee = fill.get("maker_fee", fill.get("makerFee", 0))
            else:
                continue

            trade_updates.append(
                self._build_trade_update_from_fill(
                    fill_event=fill,
                    tracked_order=order,
                    exchange_order_id=target_id,
                    market_id=fill.get("market_id", fill.get("marketId", market_id)),
                    is_maker=is_maker,
                    raw_fee=raw_fee,
                )
            )
        return trade_updates

    async def _request_order_status(self, tracked_order: InFlightOrder) -> OrderUpdate:
        exchange_order_id = tracked_order.exchange_order_id or await tracked_order.get_exchange_order_id()
        open_orders = await self._api_get(
            path_url=CONSTANTS.ACCOUNT_ORDERS_PATH_URL.format(account_id=self._account_id),
            limit_id=CONSTANTS.ACCOUNT_ORDERS_PATH_URL,
        )
        now_ts = self._safe_current_timestamp()
        for order_data in open_orders:
            if str(order_data.get("orderId")) == str(exchange_order_id):
                orig_size = utils.unscale_size(order_data.get("originalSize", order_data.get("remainingSize", "0")))
                rem_size = utils.unscale_size(order_data.get("remainingSize", "0"))
                if rem_size == Decimal("0"):
                    new_state = OrderState.FILLED
                elif rem_size < orig_size:
                    new_state = OrderState.PARTIALLY_FILLED
                else:
                    new_state = OrderState.OPEN
                return OrderUpdate(
                    trading_pair=tracked_order.trading_pair,
                    update_timestamp=float(order_data.get("timestamp", now_ts * 1000)) / 1000.0,
                    new_state=new_state,
                    client_order_id=tracked_order.client_order_id,
                    exchange_order_id=str(exchange_order_id),
                )

        # Not present on the open orders list — infer terminal state from executed amount
        terminal_state = (
            OrderState.FILLED
            if tracked_order.executed_amount_base >= tracked_order.amount and tracked_order.amount > Decimal("0")
            else OrderState.CANCELED
        )
        return OrderUpdate(
            trading_pair=tracked_order.trading_pair,
            update_timestamp=now_ts,
            new_state=terminal_state,
            client_order_id=tracked_order.client_order_id,
            exchange_order_id=str(exchange_order_id or ""),
        )

    async def _set_trading_pair_leverage(self, trading_pair: str, leverage: int) -> Tuple[bool, str]:
        if leverage <= 0:
            return False, "Leverage must be a positive integer."
        max_lev = self._default_max_leverage(trading_pair)
        if leverage > max_lev:
            return False, f"Requested leverage {leverage}x exceeds market maximum {max_lev}x."
        self._pair_leverage[trading_pair] = int(leverage)
        return True, ""

    async def _trading_pair_position_mode_set(
        self,
        mode: PositionMode,
        trading_pair: str,
    ) -> Tuple[bool, str]:
        if mode != PositionMode.ONEWAY:
            return False, "Parcl V4 only supports ONEWAY net position mode."
        return True, ""

    def _get_open_position_for_pair(self, trading_pair: str) -> Optional[Position]:
        for pos in self._perpetual_trading.account_positions.values():
            if pos.trading_pair == trading_pair and pos.amount != Decimal("0"):
                return pos
        return None

    async def _fetch_live_position_funding_state(
        self,
        market_id: str,
    ) -> Optional[Tuple[float, Decimal]]:
        """
        Fetch the live `(opened_at_sec, cumulative_funding_usdc)` for `market_id`
        directly from `GET /v1/accounts/{account_id}/positions`. Returns `None`
        when the account is flat on `market_id` or unconfigured.
        """
        if not self._account_id:
            return None
        positions_data = await self._api_get(
            path_url=CONSTANTS.ACCOUNT_POSITIONS_PATH_URL.format(account_id=self._account_id),
            limit_id=CONSTANTS.ACCOUNT_POSITIONS_PATH_URL,
        )
        for raw_pos in positions_data:
            if str(raw_pos.get("marketId")) != str(market_id):
                continue
            size = utils.unscale_size(raw_pos.get("size", "0"))
            if size == Decimal("0"):
                return None
            opened_at_raw = raw_pos.get("openedAt")
            opened_at_sec = self._timestamp_to_seconds(opened_at_raw) if opened_at_raw is not None else 0.0
            cum_funding = utils.unscale_usdc(raw_pos.get("cumulativeFunding", "0"))
            return opened_at_sec, cum_funding
        return None

    async def _fetch_last_fee_payment(self, trading_pair: str) -> Tuple[float, Decimal, Decimal]:
        """
        Return `(last_funding_ts_sec, funding_rate, signed_payment)` using the
        exact on-chain `cumulativeFunding` delta from Parcl V4 when a new
        funding settlement has occurred for an open position.

        - On the initial startup poll (`trading_pair` not yet in
          `_last_funding_fee_payment_ts`, invoked with `fire_event_on_new=False`),
          returns `(last_ts_sec, Decimal("-1"), Decimal("-1"))` and seeds the
          position's `cumulativeFunding` baseline so pre-start settlements are
          never replayed once positions load.
        - On subsequent polls, computes exact `current_cumulative_funding -
          baseline_cumulative_funding` from live account state so post-settlement
          position size changes and oracle price moves never distort reported
          payments.
        """
        try:
            market_id = await self.exchange_symbol_associated_to_pair(trading_pair=trading_pair)
            funding_data = await self._api_get(
                path_url=CONSTANTS.FUNDING_PATH_URL.format(market_id=market_id),
                limit_id=CONSTANTS.FUNDING_PATH_URL,
            )
            raw_last_ts = funding_data.get("lastFundingTimestamp", 0)
            if not raw_last_ts:
                return 0, Decimal("-1"), Decimal("-1")
            last_ts_sec = self._timestamp_to_seconds(raw_last_ts)
            if last_ts_sec <= 0:
                return 0, Decimal("-1"), Decimal("-1")

            ts_map = getattr(self, "_last_funding_fee_payment_ts", {})
            # Initial startup baseline poll (fire_event_on_new=False in base class):
            # record last_ts_sec and seed cumulativeFunding without emitting an old payment.
            if trading_pair not in ts_map:
                try:
                    live_state = await self._fetch_live_position_funding_state(market_id)
                    if live_state is not None:
                        self._position_cumulative_funding[trading_pair] = live_state
                except Exception:
                    pass
                return last_ts_sec, Decimal("-1"), Decimal("-1")

            prev_ts = ts_map.get(trading_pair, 0)
            if prev_ts > 0 and last_ts_sec <= prev_ts:
                return 0, Decimal("-1"), Decimal("-1")

            # A new funding settlement occurred on the exchange; read live on-chain
            # cumulativeFunding delta for this position.
            live_state = await self._fetch_live_position_funding_state(market_id)
            if live_state is None:
                self._position_cumulative_funding.pop(trading_pair, None)
                ts_map[trading_pair] = last_ts_sec
                return 0, Decimal("-1"), Decimal("-1")

            opened_at_sec, current_cum = live_state
            if opened_at_sec > 0 and last_ts_sec <= opened_at_sec:
                self._position_cumulative_funding[trading_pair] = (opened_at_sec, current_cum)
                ts_map[trading_pair] = last_ts_sec
                return 0, Decimal("-1"), Decimal("-1")

            prev_baseline = self._position_cumulative_funding.get(trading_pair)
            if prev_baseline is not None and prev_baseline[0] == opened_at_sec:
                payment = current_cum - prev_baseline[1]
            else:
                payment = current_cum

            self._position_cumulative_funding[trading_pair] = (opened_at_sec, current_cum)
            if payment == Decimal("0"):
                ts_map[trading_pair] = last_ts_sec
                return 0, Decimal("-1"), Decimal("-1")

            funding_rate = utils.unscale_funding_rate(funding_data.get("fundingRate", "0"))
            return last_ts_sec, funding_rate, payment
        except Exception:
            return 0, Decimal("-1"), Decimal("-1")

    @staticmethod
    def build_deterministic_trade_id(
        market_id: Any,
        taker_order_id: Any,
        maker_order_id: Any,
        price: Any,
        size: Any,
    ) -> str:
        """
        Build a deterministic `trade_id` from immutable fill fields only
        (`market_id`, `taker_order_id`, `maker_order_id`, scaled `price`,
        scaled `size`).

        Identical across `POST /v1/tx` `Fill` events, WebSocket `fill` messages,
        and REST `GET /v1/markets/{id}/trades` rows so Hummingbot deduplicates
        fills reliably across all channels.
        """
        def _norm(val: Any) -> str:
            try:
                return str(int(val))
            except (TypeError, ValueError):
                return str(val)

        return (
            f"{_norm(market_id)}:{_norm(taker_order_id)}:{_norm(maker_order_id)}"
            f":{_norm(price)}:{_norm(size)}"
        )

    def _build_trade_update_from_fill(
        self,
        fill_event: Dict[str, Any],
        tracked_order: InFlightOrder,
        exchange_order_id: str,
        market_id: Any,
        is_maker: bool,
        raw_fee: Any,
    ) -> TradeUpdate:
        taker_oid = fill_event.get("taker_order_id", fill_event.get("takerOrderId", 0))
        maker_oid = fill_event.get("maker_order_id", fill_event.get("makerOrderId", 0))
        raw_price = fill_event["price"]
        raw_size = fill_event["size"]

        fill_price = utils.unscale_price(raw_price)
        fill_size = utils.unscale_size(raw_size)
        fee_usdc = utils.unscale_usdc(raw_fee)  # Can be negative (maker rebate)
        raw_ts = fill_event.get("timestamp")
        fill_ts = self._timestamp_to_seconds(raw_ts) if raw_ts is not None else self._safe_current_timestamp()
        trade_id = self.build_deterministic_trade_id(
            market_id=market_id,
            taker_order_id=taker_oid,
            maker_order_id=maker_oid,
            price=raw_price,
            size=raw_size,
        )

        fee = TradeFeeBase.new_perpetual_fee(
            fee_schema=self.trade_fee_schema(),
            position_action=tracked_order.position,
            percent_token=CONSTANTS.QUOTE_ASSET,
            flat_fees=[TokenAmount(amount=fee_usdc, token=CONSTANTS.QUOTE_ASSET)],
        )

        return TradeUpdate(
            trade_id=trade_id,
            client_order_id=tracked_order.client_order_id,
            exchange_order_id=exchange_order_id,
            trading_pair=tracked_order.trading_pair,
            fill_timestamp=fill_ts,
            fill_price=fill_price,
            fill_base_amount=fill_size,
            fill_quote_amount=fill_price * fill_size,
            fee=fee,
            is_taker=not is_maker,
        )

    def _find_tracked_order_by_exchange_id(
        self,
        exchange_order_id: str,
        fallback_client_order_id: Optional[str] = None,
    ) -> Optional[InFlightOrder]:
        client_order_id = self._exchange_order_id_to_client_id.get(exchange_order_id) or fallback_client_order_id
        if client_order_id:
            tracked = self._order_tracker.all_fillable_orders.get(client_order_id)
            if tracked is not None:
                return tracked
        return self._order_tracker.all_fillable_orders_by_exchange_order_id.get(exchange_order_id)

    def _process_fill_event(
        self,
        fill_event: Dict[str, Any],
        tx_hash: Optional[str] = None,
        fallback_client_order_id: Optional[str] = None,
    ) -> Optional[TradeUpdate]:
        """
        Parse a Parcl V4 `Fill` event (from `TxExecutionResponse` or WS `fills`)
        and attribute the fill to our account whether we were taker or maker.
        Negative fees represent maker rebates.
        """
        taker_account_id = int(fill_event.get("taker_account_id", -1))
        maker_account_id = int(fill_event.get("maker_account_id", -1))

        if taker_account_id == self._account_id:
            exch_order_id = str(fill_event["taker_order_id"])
            raw_fee = fill_event.get("taker_fee", 0)
            is_maker = False
        elif maker_account_id == self._account_id:
            exch_order_id = str(fill_event["maker_order_id"])
            raw_fee = fill_event.get("maker_fee", 0)
            is_maker = True
        else:
            return None

        tracked_order = self._find_tracked_order_by_exchange_id(
            exchange_order_id=exch_order_id,
            fallback_client_order_id=fallback_client_order_id,
        )
        if tracked_order is None:
            return None

        resolved_market_id = fill_event.get("market_id", fill_event.get("marketId"))
        if resolved_market_id is None and self._trading_pair_symbol_map is not None:
            resolved_market_id = self._trading_pair_symbol_map.inverse.get(tracked_order.trading_pair, 0)

        trade_update = self._build_trade_update_from_fill(
            fill_event=fill_event,
            tracked_order=tracked_order,
            exchange_order_id=exch_order_id,
            market_id=resolved_market_id if resolved_market_id is not None else 0,
            is_maker=is_maker,
            raw_fee=raw_fee,
        )
        self._order_tracker.process_trade_update(trade_update)
        return trade_update

    async def _user_stream_event_listener(self) -> None:
        async for event_message in self._iter_user_event_queue():
            try:
                msg_type = event_message.get("type")
                if msg_type == CONSTANTS.WS_MSG_ORDER_PLACED:
                    exch_order_id = str(event_message["order_id"])
                    tracked = self._find_tracked_order_by_exchange_id(exch_order_id)
                    if tracked is not None:
                        order_update = OrderUpdate(
                            trading_pair=tracked.trading_pair,
                            update_timestamp=self._safe_current_timestamp(),
                            new_state=OrderState.OPEN,
                            client_order_id=tracked.client_order_id,
                            exchange_order_id=exch_order_id,
                        )
                        self._order_tracker.process_order_update(order_update)

                elif msg_type == CONSTANTS.WS_MSG_ORDER_CANCELED:
                    exch_order_id = str(event_message["order_id"])
                    tracked = self._find_tracked_order_by_exchange_id(exch_order_id)
                    if tracked is not None:
                        reason = str(event_message.get("reason", "UserCanceled"))
                        new_state = CONSTANTS.CANCEL_REASON_ORDER_STATE.get(reason, OrderState.CANCELED)
                        order_update = OrderUpdate(
                            trading_pair=tracked.trading_pair,
                            update_timestamp=self._safe_current_timestamp(),
                            new_state=new_state,
                            client_order_id=tracked.client_order_id,
                            exchange_order_id=exch_order_id,
                        )
                        self._order_tracker.process_order_update(order_update)

                elif msg_type == CONSTANTS.WS_MSG_FILL:
                    self._process_fill_event(event_message)
                    # Refresh positions/balances asynchronously after fills
                    await self._update_positions()
                    await self._update_balances()

                elif msg_type == CONSTANTS.WS_MSG_LIQUIDATION:
                    self.logger().warning(
                        f"Parcl V4 liquidation event received for account {self._account_id}: {event_message}"
                    )
                    await self._update_positions()
                    await self._update_balances()
            except asyncio.CancelledError:
                raise
            except Exception:
                self.logger().error(
                    "Unexpected error processing Parcl V4 user stream message.",
                    exc_info=True,
                )
                await self._sleep(1.0)
