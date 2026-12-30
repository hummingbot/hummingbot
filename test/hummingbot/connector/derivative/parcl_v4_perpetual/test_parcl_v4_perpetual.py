from __future__ import annotations

import asyncio
import json
import logging
import sys
import types
import unittest
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock


def _find_repo_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (
            parent
            / "hummingbot"
            / "connector"
            / "derivative"
            / "parcl_v4_perpetual"
            / "parcl_v4_perpetual_constants.py"
        ).is_file():
            return parent
    return Path(__file__).resolve().parent.parent


REPO_ROOT = _find_repo_root()
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _install_standalone_hummingbot_shims() -> None:
    """
    Install minimal Hummingbot interface shims ONLY when running outside a
    fully installed/compiled Hummingbot Python environment.
    """
    try:
        import hummingbot.connector.perpetual_derivative_py_base  # noqa: F401
        return
    except ImportError:
        pass

    # Clear any partially imported hummingbot modules from the failed probe
    for key in [k for k in sys.modules if k == "hummingbot" or k.startswith("hummingbot.")]:
        del sys.modules[key]

    # Minimal pydantic shim if not installed
    try:
        import pydantic  # noqa: F401
    except ImportError:
        pydantic_mod = types.ModuleType("pydantic")

        def _shim_field(default: Any = None, **kwargs: Any) -> Any:
            return default

        pydantic_mod.Field = _shim_field  # type: ignore[attr-defined]
        sys.modules["pydantic"] = pydantic_mod

    # Minimal bidict shim if not installed
    try:
        import bidict  # noqa: F401
    except ImportError:
        bidict_mod = types.ModuleType("bidict")

        class _SimpleBidict(dict):
            @property
            def inverse(self) -> Dict[Any, Any]:
                return {v: k for k, v in self.items()}

        bidict_mod.bidict = _SimpleBidict  # type: ignore[attr-defined]
        sys.modules["bidict"] = bidict_mod

    def _register_pkg(name: str, fs_path: Optional[Path] = None) -> types.ModuleType:
        mod = sys.modules.get(name)
        if mod is None:
            mod = types.ModuleType(name)
            sys.modules[name] = mod
        if fs_path is not None:
            mod.__path__ = [str(fs_path)]  # type: ignore[attr-defined]
        elif not hasattr(mod, "__path__"):
            mod.__path__ = []  # type: ignore[attr-defined]
        return mod

    # Anchor real repo paths so `hummingbot.connector.derivative.parcl_v4_perpetual` resolves to disk
    _register_pkg("hummingbot", REPO_ROOT / "hummingbot")
    _register_pkg("hummingbot.connector", REPO_ROOT / "hummingbot" / "connector")
    _register_pkg("hummingbot.connector.derivative", REPO_ROOT / "hummingbot" / "connector" / "derivative")
    _register_pkg("hummingbot.client")
    _register_pkg("hummingbot.client.config")
    _register_pkg("hummingbot.core")
    _register_pkg("hummingbot.core.api_throttler")
    _register_pkg("hummingbot.core.data_type")
    _register_pkg("hummingbot.core.event")
    _register_pkg("hummingbot.core.utils")
    _register_pkg("hummingbot.core.web_assistant")
    _register_pkg("hummingbot.core.web_assistant.connections")
    _register_pkg("hummingbot.strategy")

    # hummingbot.logger
    logger_mod = types.ModuleType("hummingbot.logger")
    logger_mod.HummingbotLogger = logging.Logger  # type: ignore[attr-defined]
    sys.modules["hummingbot.logger"] = logger_mod

    # hummingbot.client.config.config_data_types
    cfg_mod = types.ModuleType("hummingbot.client.config.config_data_types")

    class BaseConnectorConfigMap:
        pass

    class BaseClientModel:
        pass

    cfg_mod.BaseConnectorConfigMap = BaseConnectorConfigMap  # type: ignore[attr-defined]
    cfg_mod.BaseClientModel = BaseClientModel  # type: ignore[attr-defined]
    sys.modules["hummingbot.client.config.config_data_types"] = cfg_mod

    # hummingbot.core.api_throttler.data_types
    throttler_dt = types.ModuleType("hummingbot.core.api_throttler.data_types")

    @dataclass
    class LinkedLimitWeightPair:
        limit_id: str
        weight: int = 1

    @dataclass
    class RateLimit:
        limit_id: str
        limit: int
        time_interval: float
        linked_limits: List[LinkedLimitWeightPair] = field(default_factory=list)

    throttler_dt.LinkedLimitWeightPair = LinkedLimitWeightPair  # type: ignore[attr-defined]
    throttler_dt.RateLimit = RateLimit  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.api_throttler.data_types"] = throttler_dt

    # hummingbot.core.api_throttler.async_throttler
    throttler_mod = types.ModuleType("hummingbot.core.api_throttler.async_throttler")

    class AsyncThrottler:
        def __init__(self, rate_limits: List[RateLimit]) -> None:
            self.rate_limits = rate_limits

    throttler_mod.AsyncThrottler = AsyncThrottler  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.api_throttler.async_throttler"] = throttler_mod

    # hummingbot.core.data_type.common
    common_mod = types.ModuleType("hummingbot.core.data_type.common")

    class TradeType(Enum):
        BUY = 1
        SELL = 2

    class OrderType(Enum):
        MARKET = 1
        LIMIT = 2
        LIMIT_MAKER = 3

    class PositionAction(Enum):
        OPEN = "OPEN"
        CLOSE = "CLOSE"
        NIL = "NIL"

    class PositionMode(Enum):
        ONEWAY = "ONEWAY"
        HEDGE = "HEDGE"

    class PositionSide(Enum):
        LONG = "LONG"
        SHORT = "SHORT"

    class PriceType(Enum):
        MidPrice = 1
        BestBid = 2
        BestAsk = 3
        LastTrade = 4

    class MarketDict(dict):
        pass

    common_mod.MarketDict = MarketDict  # type: ignore[attr-defined]
    common_mod.TradeType = TradeType  # type: ignore[attr-defined]
    common_mod.OrderType = OrderType  # type: ignore[attr-defined]
    common_mod.PositionAction = PositionAction  # type: ignore[attr-defined]
    common_mod.PositionMode = PositionMode  # type: ignore[attr-defined]
    common_mod.PositionSide = PositionSide  # type: ignore[attr-defined]
    common_mod.PriceType = PriceType  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.data_type.common"] = common_mod

    # hummingbot.core.data_type.funding_info
    funding_mod = types.ModuleType("hummingbot.core.data_type.funding_info")

    @dataclass
    class FundingInfo:
        trading_pair: str
        index_price: Decimal
        mark_price: Decimal
        next_funding_utc_timestamp: int
        rate: Decimal

    @dataclass
    class FundingInfoUpdate:
        trading_pair: str
        index_price: Optional[Decimal] = None
        mark_price: Optional[Decimal] = None
        next_funding_utc_timestamp: Optional[int] = None
        rate: Optional[Decimal] = None

    funding_mod.FundingInfo = FundingInfo  # type: ignore[attr-defined]
    funding_mod.FundingInfoUpdate = FundingInfoUpdate  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.data_type.funding_info"] = funding_mod

    # hummingbot.core.data_type.trade_fee
    fee_mod = types.ModuleType("hummingbot.core.data_type.trade_fee")

    @dataclass
    class TokenAmount:
        amount: Decimal
        token: str

    @dataclass
    class TradeFeeSchema:
        percent_fee_token: Optional[str] = None
        maker_percent_fee_decimal: Decimal = Decimal("0")
        taker_percent_fee_decimal: Decimal = Decimal("0")

    @dataclass
    class TradeFeeBase:
        percent: Decimal = Decimal("0")
        percent_token: Optional[str] = None
        flat_fees: List[TokenAmount] = field(default_factory=list)

        @classmethod
        def new_perpetual_fee(
            cls,
            fee_schema: TradeFeeSchema,
            position_action: Any,
            percent: Decimal = Decimal("0"),
            percent_token: Optional[str] = None,
            flat_fees: Optional[List[TokenAmount]] = None,
        ) -> "TradeFeeBase":
            return cls(
                percent=percent,
                percent_token=percent_token,
                flat_fees=flat_fees or [],
            )

    fee_mod.TokenAmount = TokenAmount  # type: ignore[attr-defined]
    fee_mod.TradeFeeSchema = TradeFeeSchema  # type: ignore[attr-defined]
    fee_mod.TradeFeeBase = TradeFeeBase  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.data_type.trade_fee"] = fee_mod

    # hummingbot.core.data_type.in_flight_order
    ifo_mod = types.ModuleType("hummingbot.core.data_type.in_flight_order")

    class OrderState(Enum):
        PENDING_CREATE = 0
        OPEN = 1
        PENDING_CANCEL = 2
        CANCELED = 3
        PARTIALLY_FILLED = 4
        FILLED = 5
        FAILED = 6

    @dataclass
    class InFlightOrder:
        client_order_id: str
        trading_pair: str
        order_type: OrderType
        trade_type: TradeType
        amount: Decimal
        creation_timestamp: float
        price: Decimal = Decimal("0")
        exchange_order_id: Optional[str] = None
        position: PositionAction = PositionAction.OPEN
        executed_amount_base: Decimal = Decimal("0")
        executed_amount_quote: Decimal = Decimal("0")
        order_fills: Dict[str, Any] = field(default_factory=dict)

        def update_exchange_order_id(self, exchange_order_id: str) -> None:
            self.exchange_order_id = exchange_order_id

        async def get_exchange_order_id(self) -> str:
            return str(self.exchange_order_id or "")

        def update_with_trade_update(self, trade_update: Any) -> bool:
            if trade_update.trade_id in self.order_fills:
                return False
            self.order_fills[trade_update.trade_id] = trade_update
            self.executed_amount_base += trade_update.fill_base_amount
            self.executed_amount_quote += trade_update.fill_quote_amount
            return True

    @dataclass
    class OrderUpdate:
        trading_pair: str
        update_timestamp: float
        new_state: OrderState
        client_order_id: Optional[str] = None
        exchange_order_id: Optional[str] = None

    @dataclass
    class TradeUpdate:
        trade_id: str
        client_order_id: str
        exchange_order_id: str
        trading_pair: str
        fill_timestamp: float
        fill_price: Decimal
        fill_base_amount: Decimal
        fill_quote_amount: Decimal
        fee: TradeFeeBase
        is_taker: bool = True

    ifo_mod.OrderState = OrderState  # type: ignore[attr-defined]
    ifo_mod.InFlightOrder = InFlightOrder  # type: ignore[attr-defined]
    ifo_mod.OrderUpdate = OrderUpdate  # type: ignore[attr-defined]
    ifo_mod.TradeUpdate = TradeUpdate  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.data_type.in_flight_order"] = ifo_mod

    # hummingbot.core.data_type.order_book_message
    obm_mod = types.ModuleType("hummingbot.core.data_type.order_book_message")

    class OrderBookMessageType(Enum):
        SNAPSHOT = 1
        DIFF = 2
        TRADE = 3

    @dataclass
    class OrderBookMessage:
        type: OrderBookMessageType
        content: Dict[str, Any]
        timestamp: float

        def __init__(
            self,
            message_type: OrderBookMessageType,
            content: Dict[str, Any],
            timestamp: float,
        ) -> None:
            self.type = message_type
            self.content = content
            self.timestamp = timestamp

        @property
        def trading_pair(self) -> str:
            return self.content["trading_pair"]

        @property
        def bids(self) -> List[List[float]]:
            return self.content.get("bids", [])

        @property
        def asks(self) -> List[List[float]]:
            return self.content.get("asks", [])

    obm_mod.OrderBookMessageType = OrderBookMessageType  # type: ignore[attr-defined]
    obm_mod.OrderBookMessage = OrderBookMessage  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.data_type.order_book_message"] = obm_mod

    # hummingbot.core.data_type.order_book_tracker_data_source
    obtds_mod = types.ModuleType("hummingbot.core.data_type.order_book_tracker_data_source")

    class OrderBookTrackerDataSource:
        _snapshot_messages_queue_key = "order_book_snapshot"
        _diff_messages_queue_key = "order_book_diff"
        _trade_messages_queue_key = "trade"

        def __init__(self, trading_pairs: List[str]) -> None:
            self._trading_pairs = list(trading_pairs)
            self._ws_assistant: Any = None

        @classmethod
        def logger(cls) -> logging.Logger:
            return logging.getLogger(cls.__name__)

        def add_trading_pair(self, trading_pair: str) -> None:
            if trading_pair not in self._trading_pairs:
                self._trading_pairs.append(trading_pair)

        def remove_trading_pair(self, trading_pair: str) -> None:
            if trading_pair in self._trading_pairs:
                self._trading_pairs.remove(trading_pair)

        def _time(self) -> float:
            return 1_792_000_000.0

        async def _process_websocket_messages(self, websocket_assistant: Any) -> None:
            return None

    obtds_mod.OrderBookTrackerDataSource = OrderBookTrackerDataSource  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.data_type.order_book_tracker_data_source"] = obtds_mod

    # hummingbot.core.data_type.perpetual_api_order_book_data_source
    pobds_mod = types.ModuleType("hummingbot.core.data_type.perpetual_api_order_book_data_source")

    class PerpetualAPIOrderBookDataSource(OrderBookTrackerDataSource):
        _funding_info_messages_queue_key = "funding_info"

    pobds_mod.PerpetualAPIOrderBookDataSource = PerpetualAPIOrderBookDataSource  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.data_type.perpetual_api_order_book_data_source"] = pobds_mod

    # hummingbot.core.data_type.user_stream_tracker_data_source
    ustds_mod = types.ModuleType("hummingbot.core.data_type.user_stream_tracker_data_source")

    class UserStreamTrackerDataSource:
        @classmethod
        def logger(cls) -> logging.Logger:
            return logging.getLogger(cls.__name__)

        async def _process_websocket_messages(self, websocket_assistant: Any, queue: asyncio.Queue) -> None:
            return None

    ustds_mod.UserStreamTrackerDataSource = UserStreamTrackerDataSource  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.data_type.user_stream_tracker_data_source"] = ustds_mod

    # hummingbot.core.utils.estimate_fee
    est_fee_mod = types.ModuleType("hummingbot.core.utils.estimate_fee")

    def build_perpetual_trade_fee(*args: Any, **kwargs: Any) -> TradeFeeBase:
        return TradeFeeBase(percent=Decimal("0.0005"), percent_token="USDC")

    est_fee_mod.build_perpetual_trade_fee = build_perpetual_trade_fee  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.utils.estimate_fee"] = est_fee_mod

    # hummingbot.core.web_assistant.*
    wa_auth_mod = types.ModuleType("hummingbot.core.web_assistant.auth")

    class AuthBase:
        pass

    wa_auth_mod.AuthBase = AuthBase  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.web_assistant.auth"] = wa_auth_mod

    wa_dt_mod = types.ModuleType("hummingbot.core.web_assistant.connections.data_types")

    class RESTMethod(Enum):
        GET = "GET"
        POST = "POST"
        DELETE = "DELETE"
        PUT = "PUT"

    @dataclass
    class RESTRequest:
        method: RESTMethod
        url: Optional[str] = None
        params: Optional[Dict[str, Any]] = None
        data: Any = None
        headers: Optional[Dict[str, str]] = None
        is_auth_required: bool = False
        throttler_limit_id: Optional[str] = None

    @dataclass
    class WSRequest:
        payload: Any = None
        is_auth_required: bool = False

    class WSJSONRequest(WSRequest):
        pass

    wa_dt_mod.RESTMethod = RESTMethod  # type: ignore[attr-defined]
    wa_dt_mod.RESTRequest = RESTRequest  # type: ignore[attr-defined]
    wa_dt_mod.WSRequest = WSRequest  # type: ignore[attr-defined]
    wa_dt_mod.WSJSONRequest = WSJSONRequest  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.web_assistant.connections.data_types"] = wa_dt_mod

    wa_rest_mod = types.ModuleType("hummingbot.core.web_assistant.rest_assistant")

    class RESTAssistant:
        async def execute_request(self, **kwargs: Any) -> Any:
            raise NotImplementedError

    wa_rest_mod.RESTAssistant = RESTAssistant  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.web_assistant.rest_assistant"] = wa_rest_mod

    wa_ws_mod = types.ModuleType("hummingbot.core.web_assistant.ws_assistant")

    class WSAssistant:
        async def connect(self, **kwargs: Any) -> None:
            pass

        async def send(self, request: WSRequest) -> None:
            pass

    wa_ws_mod.WSAssistant = WSAssistant  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.web_assistant.ws_assistant"] = wa_ws_mod

    wa_fac_mod = types.ModuleType("hummingbot.core.web_assistant.web_assistants_factory")

    class WebAssistantsFactory:
        def __init__(self, throttler: Any = None, auth: Any = None, **kwargs: Any) -> None:
            self._throttler = throttler
            self._auth = auth
            self._rest_assistant: Optional[RESTAssistant] = None
            self._ws_assistant: Optional[WSAssistant] = None

        async def get_rest_assistant(self) -> RESTAssistant:
            return self._rest_assistant or RESTAssistant()

        async def get_ws_assistant(self) -> WSAssistant:
            return self._ws_assistant or WSAssistant()

    wa_fac_mod.WebAssistantsFactory = WebAssistantsFactory  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.web_assistant.web_assistants_factory"] = wa_fac_mod

    # hummingbot.connector.time_synchronizer
    ts_mod = types.ModuleType("hummingbot.connector.time_synchronizer")

    class TimeSynchronizer:
        def time(self) -> float:
            return 1_792_000_000.0

    ts_mod.TimeSynchronizer = TimeSynchronizer  # type: ignore[attr-defined]
    sys.modules["hummingbot.connector.time_synchronizer"] = ts_mod

    # hummingbot.connector.utils
    cu_mod = types.ModuleType("hummingbot.connector.utils")

    def combine_to_hb_trading_pair(base: str, quote: str) -> str:
        return f"{base}-{quote}"

    cu_mod.combine_to_hb_trading_pair = combine_to_hb_trading_pair  # type: ignore[attr-defined]
    sys.modules["hummingbot.connector.utils"] = cu_mod

    # hummingbot.connector.trading_rule
    tr_mod = types.ModuleType("hummingbot.connector.trading_rule")

    @dataclass
    class TradingRule:
        trading_pair: str
        min_order_size: Decimal = Decimal("0")
        min_price_increment: Decimal = Decimal("0")
        min_base_amount_increment: Decimal = Decimal("0")
        min_notional_size: Decimal = Decimal("0")
        buy_order_collateral_token: Optional[str] = None
        sell_order_collateral_token: Optional[str] = None

    tr_mod.TradingRule = TradingRule  # type: ignore[attr-defined]
    sys.modules["hummingbot.connector.trading_rule"] = tr_mod

    # hummingbot.connector.derivative.position
    pos_mod = types.ModuleType("hummingbot.connector.derivative.position")

    @dataclass
    class Position:
        trading_pair: str
        position_side: PositionSide
        unrealized_pnl: Decimal
        entry_price: Decimal
        amount: Decimal
        leverage: Decimal

    pos_mod.Position = Position  # type: ignore[attr-defined]
    sys.modules["hummingbot.connector.derivative.position"] = pos_mod

    # hummingbot.connector.perpetual_derivative_py_base
    pdb_mod = types.ModuleType("hummingbot.connector.perpetual_derivative_py_base")

    class _SimpleOrderTracker:
        def __init__(self) -> None:
            self.all_fillable_orders: Dict[str, InFlightOrder] = {}
            self.all_fillable_orders_by_exchange_order_id: Dict[str, InFlightOrder] = {}
            self.order_updates: List[OrderUpdate] = []
            self.trade_updates: List[TradeUpdate] = []

        def start_tracking_order(self, order: InFlightOrder) -> None:
            self.all_fillable_orders[order.client_order_id] = order
            if order.exchange_order_id:
                self.all_fillable_orders_by_exchange_order_id[order.exchange_order_id] = order

        def process_order_update(self, update: OrderUpdate) -> None:
            self.order_updates.append(update)

        def process_trade_update(self, update: TradeUpdate) -> None:
            tracked = self.all_fillable_orders.get(update.client_order_id)
            if tracked is not None:
                if not tracked.update_with_trade_update(update):
                    return
            self.trade_updates.append(update)

    class _SimplePerpetualTrading:
        def __init__(self) -> None:
            self.account_positions: Dict[str, Position] = {}
            self._position_mode: PositionMode = PositionMode.ONEWAY

        def position_key(self, trading_pair: str, side: PositionSide) -> str:
            return f"{trading_pair}{side.name}" if self._position_mode == PositionMode.HEDGE else trading_pair

        def set_position(self, pos_key: str, position: Position) -> None:
            self.account_positions[pos_key] = position

        def remove_position(self, pos_key: str) -> None:
            self.account_positions.pop(pos_key, None)

    class PerpetualDerivativePyBase:
        def __init__(
            self,
            balance_asset_limit: Optional[Dict[str, Dict[str, Decimal]]] = None,
            rate_limits_share_pct: Decimal = Decimal("100"),
        ) -> None:
            self._balance_asset_limit = balance_asset_limit
            self._rate_limits_share_pct = rate_limits_share_pct
            self._throttler = AsyncThrottler(self.rate_limits_rules)
            self._time_synchronizer = TimeSynchronizer()
            self._auth = self.authenticator
            self._web_assistants_factory = self._create_web_assistants_factory()
            self._trading_pair_symbol_map: Any = None
            self._account_balances: Dict[str, Decimal] = {}
            self._account_available_balances: Dict[str, Decimal] = {}
            self._order_tracker = _SimpleOrderTracker()
            self._perpetual_trading = _SimplePerpetualTrading()
            self._last_funding_fee_payment_ts: Dict[str, float] = {}
            self._current_timestamp: float = float("nan")

        @property
        def current_timestamp(self) -> float:
            return self._current_timestamp

        def _set_current_timestamp(self, timestamp: float) -> None:
            self._current_timestamp = timestamp

        def _time(self) -> float:
            return 1_792_000_000.0

        @classmethod
        def logger(cls) -> logging.Logger:
            return logging.getLogger(cls.__name__)

        def _set_trading_pair_symbol_map(self, mapping: Any) -> None:
            self._trading_pair_symbol_map = mapping

        async def exchange_symbol_associated_to_pair(self, trading_pair: str) -> str:
            if self._trading_pair_symbol_map is None:
                raise KeyError(trading_pair)
            return self._trading_pair_symbol_map.inverse[trading_pair]

        async def trading_pair_associated_to_exchange_symbol(self, symbol: str) -> str:
            if self._trading_pair_symbol_map is None:
                raise KeyError(symbol)
            return self._trading_pair_symbol_map[symbol]

        def trade_fee_schema(self) -> TradeFeeSchema:
            return TradeFeeSchema(
                maker_percent_fee_decimal=Decimal("0.0001"),
                taker_percent_fee_decimal=Decimal("0.0005"),
            )

        async def _api_get(self, **kwargs: Any) -> Any:
            raise NotImplementedError

        async def _api_post(self, **kwargs: Any) -> Any:
            raise NotImplementedError

        async def _sleep(self, delay: float) -> None:
            await asyncio.sleep(delay)

    pdb_mod.PerpetualDerivativePyBase = PerpetualDerivativePyBase  # type: ignore[attr-defined]
    sys.modules["hummingbot.connector.perpetual_derivative_py_base"] = pdb_mod

    # Minimal StrategyV2 / strategy-script shims for testing scripts/parcl_v4_pure_mm.py
    cb_mod = types.ModuleType("hummingbot.connector.connector_base")

    class ConnectorBase:
        pass

    cb_mod.ConnectorBase = ConnectorBase  # type: ignore[attr-defined]
    sys.modules["hummingbot.connector.connector_base"] = cb_mod

    oc_mod = types.ModuleType("hummingbot.core.data_type.order_candidate")

    @dataclass
    class PerpetualOrderCandidate:
        trading_pair: str
        is_maker: bool
        order_type: OrderType
        order_side: TradeType
        amount: Decimal
        price: Decimal
        leverage: Decimal = Decimal("1")

    oc_mod.PerpetualOrderCandidate = PerpetualOrderCandidate  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.data_type.order_candidate"] = oc_mod

    ev_mod = types.ModuleType("hummingbot.core.event.events")

    @dataclass
    class OrderFilledEvent:
        timestamp: float
        order_id: str
        trading_pair: str
        trade_type: TradeType
        order_type: OrderType
        price: Decimal
        amount: Decimal

    ev_mod.OrderFilledEvent = OrderFilledEvent  # type: ignore[attr-defined]
    sys.modules["hummingbot.core.event.events"] = ev_mod

    sv2_mod = types.ModuleType("hummingbot.strategy.strategy_v2_base")

    class StrategyV2ConfigBase(BaseClientModel):
        script_file_name: str = ""
        controllers_config: List[str] = []

        def __init__(self, **kwargs: Any) -> None:
            for cls in reversed(type(self).__mro__):
                for key, value in vars(cls).items():
                    if not key.startswith("_") and not callable(value):
                        if key not in kwargs:
                            setattr(self, key, value)
            for key, value in kwargs.items():
                setattr(self, key, value)

        def load_controller_configs(self) -> List[Any]:
            return []

        def update_markets(self, markets: MarketDict) -> MarketDict:
            return markets

    class StrategyV2Base:
        markets: Dict[str, Any] = {}

        @classmethod
        def logger(cls) -> logging.Logger:
            return logging.getLogger(cls.__name__)

        @classmethod
        def init_markets(cls, config: StrategyV2ConfigBase) -> None:
            markets = MarketDict({})
            for controller_config in config.load_controller_configs():
                markets = controller_config.update_markets(markets)
            markets = config.update_markets(markets)
            cls.markets = markets

        def __init__(self, connectors: Dict[str, ConnectorBase], config: Optional[StrategyV2ConfigBase] = None) -> None:
            self.connectors = connectors
            self.config = config
            self.current_timestamp: float = 0.0

        def get_active_orders(self, connector_name: str) -> List[Any]:
            return []

        def log_with_clock(self, log_level: int, msg: str) -> None:
            self.logger().log(log_level, msg)

        def notify_hb_app_with_timestamp(self, msg: str) -> None:
            pass

    sv2_mod.StrategyV2ConfigBase = StrategyV2ConfigBase  # type: ignore[attr-defined]
    sv2_mod.StrategyV2Base = StrategyV2Base  # type: ignore[attr-defined]
    sys.modules["hummingbot.strategy.strategy_v2_base"] = sv2_mod


_install_standalone_hummingbot_shims()

# Now import the real Parcl V4 connector modules
from hummingbot.connector.derivative.parcl_v4_perpetual import (  # noqa: E402
    parcl_v4_perpetual_constants as CONSTANTS,
    parcl_v4_perpetual_utils as utils,
    parcl_v4_perpetual_web_utils as web_utils,
)
from hummingbot.connector.derivative.parcl_v4_perpetual.parcl_v4_perpetual_api_order_book_data_source import (  # noqa: E402
    ParclV4PerpetualAPIOrderBookDataSource,
)
from hummingbot.connector.derivative.parcl_v4_perpetual.parcl_v4_perpetual_auth import (  # noqa: E402
    MonotonicMillisecondNonceAllocator,
    ParclV4PerpetualAuth,
    _pure_ed25519_public_key,
    _pure_ed25519_sign,
    _pure_ed25519_verify,
    verify_ed25519_signature,
)
from hummingbot.connector.derivative.parcl_v4_perpetual.parcl_v4_perpetual_derivative import (  # noqa: E402
    ParclV4PerpetualDerivative,
)
from hummingbot.connector.derivative.parcl_v4_perpetual.parcl_v4_perpetual_user_stream_data_source import (  # noqa: E402
    ParclV4PerpetualAPIUserStreamDataSource,
)
from hummingbot.core.data_type.common import OrderType, PositionAction, PositionMode, PositionSide, TradeType  # noqa: E402
from hummingbot.core.data_type.funding_info import FundingInfoUpdate  # noqa: E402
from hummingbot.core.data_type.in_flight_order import InFlightOrder, OrderState  # noqa: E402
from hummingbot.core.data_type.order_book_message import OrderBookMessageType  # noqa: E402
from hummingbot.core.web_assistant.connections.data_types import RESTMethod, RESTRequest  # noqa: E402


# Sample Parcl V4 /v1/markets payload matching docs/pages/api/rest.md verbatim
SAMPLE_MARKETS = [
    {
        "marketId": 65537,
        "name": "NYC",
        "status": "Active",
        "markPrice": "47364000000",
        "bestBid": "47018000000",
        "bestAsk": "47271000000",
        "oraclePrice": "47260000000",
        "oracleStatus": "Active",
        "fundingRate": "8000",
        "openInterestLong": "1932643",
        "openInterestShort": "1932643",
        "maxOpenInterest": "209582093",
        "initialMarginRatioBps": 1000,
        "maintenanceMarginRatioBps": 500,
        "backstopAccountId": 14,
        "feeTiersEndpoint": "/v1/fee-tiers",
        "lastOraclePrice": "47260000000",
        "lastOracleTimestamp": 1791978686087,
        "oracleValidUntil": 1899999999,
        "tickSize": "1000000",
        "lastFundingTimestamp": 1791997929879,
        "fundingIntervalSecs": 3600,
        "assetClass": "RealEstate",
        "priceBandBps": 1000,
        "interestRateMicroBps": 64,
        "maxFundingRateBps": 50,
        "premiumMultiplierBps": 2500,
        "depthThresholdLamports": "2000000000",
        "marginTiers": [
            {
                "notionalFloor": "0",
                "maxLeverage": 10,
                "maintenanceMarginRatioBps": 500,
                "maintenanceDeduction": "0",
            }
        ],
        "isolatedOnly": False,
    },
    {
        "marketId": 65540,
        "name": "MIAMI",
        "status": "Active",
        "markPrice": "31250000000",
        "bestBid": "31100000000",
        "bestAsk": "31400000000",
        "oraclePrice": "31200000000",
        "oracleStatus": "Active",
        "fundingRate": "-50000",
        "openInterestLong": "500000",
        "openInterestShort": "450000",
        "maxOpenInterest": "100000000",
        "initialMarginRatioBps": 2000,
        "maintenanceMarginRatioBps": 1000,
        "backstopAccountId": 14,
        "feeTiersEndpoint": "/v1/fee-tiers",
        "lastOraclePrice": "31200000000",
        "lastOracleTimestamp": 1791978686087,
        "oracleValidUntil": 1899999999,
        "tickSize": "5000000",
        "lastFundingTimestamp": 1791997929879,
        "fundingIntervalSecs": 3600,
        "assetClass": "RealEstate",
        "priceBandBps": 500,
        "interestRateMicroBps": 64,
        "maxFundingRateBps": 50,
        "premiumMultiplierBps": 2500,
        "depthThresholdLamports": "2000000000",
        "marginTiers": [],
        "isolatedOnly": True,
    },
    {
        "marketId": 65599,
        "name": "PAUSED_CITY",
        "status": "Paused",
        "oraclePrice": "10000000000",
        "oracleStatus": "Halted",
        "tickSize": "1000000",
        "isolatedOnly": False,
    },
]

# RFC 8032 Section 7.1 Test Vector 1 & 2 seeds/pubkeys/signatures
RFC8032_TV1_SEED = "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"  # noqa: mock
RFC8032_TV1_PUBKEY = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"  # noqa: mock
RFC8032_TV1_SIG_EMPTY = (
    "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"  # noqa: mock
    "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"  # noqa: mock
)

RFC8032_TV2_SEED = "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb"  # noqa: mock
RFC8032_TV2_PUBKEY = "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c"  # noqa: mock
RFC8032_TV2_SIG_0X72 = (
    "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"  # noqa: mock
    "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"  # noqa: mock
)


class TestParclV4AuthAndSigning(unittest.IsolatedAsyncioTestCase):
    def test_rfc8032_ed25519_test_vectors(self) -> None:
        """Verify Ed25519 signing matches official RFC 8032 Section 7.1 test vectors."""
        auth1 = ParclV4PerpetualAuth(
            agent_private_key=RFC8032_TV1_SEED,
            chain_id=CONSTANTS.CHAIN_IDS[CONSTANTS.TESTNET_DOMAIN],
        )
        self.assertEqual(auth1.public_key_bytes.hex(), RFC8032_TV1_PUBKEY)
        sig1 = auth1.sign_raw(b"")
        self.assertEqual(sig1.hex(), RFC8032_TV1_SIG_EMPTY)
        self.assertTrue(verify_ed25519_signature(auth1.public_key_bytes, b"", sig1))

        auth2 = ParclV4PerpetualAuth(
            agent_private_key=f"0x{RFC8032_TV2_SEED}",
            chain_id=CONSTANTS.CHAIN_IDS[CONSTANTS.TESTNET_DOMAIN],
        )
        self.assertEqual(auth2.public_key_bytes.hex(), RFC8032_TV2_PUBKEY)
        sig2 = auth2.sign_raw(b"\x72")
        self.assertEqual(sig2.hex(), RFC8032_TV2_SIG_0X72)
        self.assertTrue(verify_ed25519_signature(auth2.public_key_bytes, b"\x72", sig2))
        self.assertFalse(verify_ed25519_signature(auth2.public_key_bytes, b"\x73", sig2))

        # Directly exercise the pure-Python RFC 8032 Ed25519 fallback regardless of installed crypto backend
        seed1 = bytes.fromhex(RFC8032_TV1_SEED)
        pub1 = _pure_ed25519_public_key(seed1)
        self.assertEqual(pub1.hex(), RFC8032_TV1_PUBKEY)
        pure_sig1 = _pure_ed25519_sign(seed1, b"")
        self.assertEqual(pure_sig1.hex(), RFC8032_TV1_SIG_EMPTY)
        self.assertTrue(_pure_ed25519_verify(pub1, b"", pure_sig1))
        self.assertFalse(_pure_ed25519_verify(pub1, b"tampered", pure_sig1))

    def test_canonical_json_byte_binding_no_whitespace_drift(self) -> None:
        """
        Verify exact `JSON.stringify([chainId, transaction, nonce, timestamp])` signing
        and that the submitted envelope contains the exact signed `transaction` substring.
        """
        chain_id = "parcl-v4:devnet:chain-2"
        auth = ParclV4PerpetualAuth(agent_private_key=RFC8032_TV1_SEED, chain_id=chain_id)
        tx = {
            "PlaceOrder": {
                "account_id": 27,
                "market_id": 65537,
                "side": "Long",
                "order_type": "Limit",
                "price": 28_000_000_000,
                "size": 100_000,
                "trigger_price": None,
                "reduce_only": False,
                "post_only": True,
                "time_in_force": "GTC",
                "take_profit": None,
                "stop_loss": None,
            }
        }
        nonce = 1777725953635
        timestamp = 1777725953

        signed = auth.sign_transaction(tx, nonce=nonce, timestamp=timestamp)
        expected_signing_bytes = json.dumps(
            [chain_id, tx, nonce, timestamp],
            separators=(",", ":"),
        ).encode("utf-8")

        self.assertEqual(signed.signing_bytes, expected_signing_bytes)
        self.assertEqual(len(signed.signer), 32)
        self.assertEqual(len(signed.signature), 64)
        self.assertTrue(
            verify_ed25519_signature(
                bytes(signed.signer),
                expected_signing_bytes,
                bytes(signed.signature),
            )
        )

        # Ensure exact transaction substring is embedded verbatim with zero whitespace drift
        expected_tx_substring = json.dumps(tx, separators=(",", ":"))
        self.assertIn(f'"transaction":{expected_tx_substring},', signed.body_str)
        self.assertNotIn(": ", signed.body_str)
        self.assertNotIn(", ", signed.body_str)

        # Modifying whitespace in the message must fail signature verification
        drifted_bytes = json.dumps([chain_id, tx, nonce, timestamp]).encode("utf-8")
        self.assertNotEqual(drifted_bytes, expected_signing_bytes)
        self.assertFalse(
            verify_ed25519_signature(
                bytes(signed.signer),
                drifted_bytes,
                bytes(signed.signature),
            )
        )

    def test_monotonic_ms_nonce_allocator(self) -> None:
        """Nonces must increment strictly monotonically inside the same millisecond and track clock."""
        clock_ms = [1777725953635]
        alloc = MonotonicMillisecondNonceAllocator(time_ms_provider=lambda: clock_ms[0])

        n1, t1 = alloc.allocate()
        n2, t2 = alloc.allocate()
        n3, t3 = alloc.allocate()
        self.assertEqual((n1, t1), (1777725953635, 1777725953))
        self.assertEqual((n2, t2), (1777725953636, 1777725953))
        self.assertEqual((n3, t3), (1777725953637, 1777725953))

        # Jump clock forward by 2 seconds
        clock_ms[0] = 1777725955635
        n4, t4 = alloc.allocate()
        self.assertEqual((n4, t4), (1777725955635, 1777725955))

    async def test_rest_authenticate_preserves_signed_envelope(self) -> None:
        auth = ParclV4PerpetualAuth(
            agent_private_key=RFC8032_TV1_SEED,
            chain_id=CONSTANTS.CHAIN_IDS[CONSTANTS.TESTNET_DOMAIN],
            time_ms_provider=lambda: 1777725953636,
        )
        tx = {"CancelOrder": {"order_id": 12345}}
        # Path 1: dict payload passed directly
        req = RESTRequest(
            method=RESTMethod.POST,
            url="https://v4-api.dev.parcllabs.com/v1/tx",
            data=tx,
            is_auth_required=True,
        )
        authed = await auth.rest_authenticate(req)

        self.assertEqual(authed.headers["Content-Type"], "application/json")
        self.assertIsInstance(authed.data, str)
        envelope = json.loads(authed.data)
        self.assertEqual(envelope["chain_id"], "parcl-v4:devnet:chain-2")
        self.assertEqual(envelope["transaction"], tx)
        self.assertEqual(envelope["nonce"], 1777725953636)
        self.assertEqual(envelope["timestamp"], 1777725953)
        msg = json.dumps(
            [envelope["chain_id"], envelope["transaction"], envelope["nonce"], envelope["timestamp"]],
            separators=(",", ":"),
        ).encode("utf-8")
        self.assertTrue(
            verify_ed25519_signature(bytes(envelope["signer"]), msg, bytes(envelope["signature"]))
        )

        # Path 2: RESTAssistant pre-serializes `data` with json.dumps(tx) (with spaces) before calling rest_authenticate
        rest_assistant_serialized = json.dumps(tx)
        req_str = RESTRequest(
            method=RESTMethod.POST,
            url="https://v4-api.dev.parcllabs.com/v1/tx",
            data=rest_assistant_serialized,
            is_auth_required=True,
        )
        authed_str = await auth.rest_authenticate(req_str)
        self.assertIsInstance(authed_str.data, str)
        self.assertNotIn(": ", authed_str.data)
        env2 = json.loads(authed_str.data)
        self.assertEqual(env2["transaction"], tx)
        msg2 = json.dumps(
            [env2["chain_id"], env2["transaction"], env2["nonce"], env2["timestamp"]],
            separators=(",", ":"),
        ).encode("utf-8")
        self.assertTrue(
            verify_ed25519_signature(bytes(env2["signer"]), msg2, bytes(env2["signature"]))
        )

        # Path 3: defensive unwrap if a pre-signed JSON string was json.dumps'd by RESTAssistant
        double_encoded = json.dumps(authed_str.data)
        req_wrapped = RESTRequest(
            method=RESTMethod.POST,
            url="https://v4-api.dev.parcllabs.com/v1/tx",
            data=double_encoded,
            is_auth_required=True,
        )
        authed_unwrapped = await auth.rest_authenticate(req_wrapped)
        self.assertEqual(authed_unwrapped.data, authed_str.data)


class TestParclV4MarketsScalingAndUtils(unittest.TestCase):
    def test_dynamic_market_mapping(self) -> None:
        id_to_pair, pair_to_id = utils.build_market_mappings(SAMPLE_MARKETS)
        self.assertEqual(id_to_pair[65537], "NYC-USDC")
        self.assertEqual(pair_to_id["NYC-USDC"], 65537)
        self.assertEqual(id_to_pair[65540], "MIAMI-USDC")
        self.assertEqual(pair_to_id["MIAMI-USDC"], 65540)
        # Paused markets must be filtered out
        self.assertNotIn(65599, id_to_pair)
        self.assertNotIn("PAUSED_CITY-USDC", pair_to_id)

        # Multi-word market names normalize safely without breaking Hummingbot '-' delimiter
        self.assertEqual(utils.market_name_to_trading_pair("Miami Beach"), "MIAMI_BEACH-USDC")

    def test_fixed_point_scaling_and_tick_rounding(self) -> None:
        self.assertEqual(utils.unscale_price("47260000000"), Decimal("472.6"))
        self.assertEqual(utils.unscale_size("3173867"), Decimal("3.173867"))
        self.assertEqual(utils.unscale_usdc("250000000"), Decimal("250"))
        self.assertEqual(utils.unscale_funding_rate("100000"), Decimal("0.0001"))  # 1 bp = 100000 at 1e9
        self.assertEqual(utils.unscale_funding_rate("8000"), Decimal("0.000008"))

        # Tick size 1_000_000 (= $0.01) snaps downward to exact tick multiple
        self.assertEqual(
            utils.scale_price_to_int(Decimal("472.619"), tick_size_int=1_000_000),
            47_261_000_000,
        )
        # Tick size 5_000_000 (= $0.05) snaps downward to $312.05
        self.assertEqual(
            utils.scale_price_to_int(Decimal("312.089"), tick_size_int=5_000_000),
            31_205_000_000,
        )
        self.assertEqual(utils.scale_size_to_int(Decimal("0.1234567")), 123_456)

    def test_price_band_clamping(self) -> None:
        oracle = Decimal("472.60")
        tick = Decimal("0.01")
        # 1000 bps = ±10% -> [425.34, 519.86]
        self.assertEqual(utils.clamp_price_to_band(Decimal("600.00"), oracle, 1000, tick), Decimal("519.86"))
        self.assertEqual(utils.clamp_price_to_band(Decimal("300.00"), oracle, 1000, tick), Decimal("425.34"))
        self.assertEqual(utils.clamp_price_to_band(Decimal("470.18"), oracle, 1000, tick), Decimal("470.18"))

    def test_fee_tier_selection(self) -> None:
        tiers = [
            {"asset_class": "RealEstate", "min_volume_30d": 0, "maker_fee_bps": 1, "taker_fee_bps": 5},
            {"asset_class": "RealEstate", "min_volume_30d": 10_000_000_000, "maker_fee_bps": -1, "taker_fee_bps": 3},
            {"asset_class": "Crypto", "min_volume_30d": 0, "maker_fee_bps": 0, "taker_fee_bps": 4},
        ]
        chosen = utils.select_fee_tier(tiers, asset_class="RealEstate", fee_tier_volume_30d=37_581_522_814)
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen["maker_fee_bps"], -1)  # Maker rebate tier


class TestParclV4OrderBookAndUserStream(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.connector = ParclV4PerpetualDerivative(
            parcl_v4_perpetual_account_id="12",
            parcl_v4_perpetual_agent_private_key=RFC8032_TV1_SEED,
            trading_pairs=["NYC-USDC", "MIAMI-USDC"],
            domain=CONSTANTS.TESTNET_DOMAIN,
        )
        self.connector._set_current_timestamp(1_792_000_000.0)
        self.connector._initialize_trading_pair_symbols_from_exchange_info(SAMPLE_MARKETS)
        self.ob_ds = ParclV4PerpetualAPIOrderBookDataSource(
            trading_pairs=["NYC-USDC", "MIAMI-USDC"],
            connector=self.connector,
            api_factory=self.connector._web_assistants_factory,
            domain=CONSTANTS.TESTNET_DOMAIN,
        )
        self.user_ds = ParclV4PerpetualAPIUserStreamDataSource(
            auth=self.connector._auth,
            account_id=12,
            api_factory=self.connector._web_assistants_factory,
            domain=CONSTANTS.TESTNET_DOMAIN,
        )

    async def test_orderbook_snapshot_parsing_and_ws_routing(self) -> None:
        ws_snapshot = {
            "type": "orderbookSnapshot",
            "market_id": 65537,
            "bids": [
                {"price": "46977000000", "size": "1200000", "orderCount": 3},
                {"price": "47018000000", "size": "500000", "orderCount": 1},
            ],
            "asks": [
                {"price": "47303000000", "size": "800000", "orderCount": 2},
                {"price": "47271000000", "size": "300000", "orderCount": 1},
            ],
        }
        # Must route to snapshot queue (full snapshot replacement, NOT diff)
        self.assertEqual(
            self.ob_ds._channel_originating_message(ws_snapshot),
            self.ob_ds._snapshot_messages_queue_key,
        )

        queue: asyncio.Queue = asyncio.Queue()
        await self.ob_ds._parse_order_book_snapshot_message(ws_snapshot, queue)
        msg = queue.get_nowait()

        self.assertEqual(msg.type, OrderBookMessageType.SNAPSHOT)
        self.assertEqual(msg.trading_pair, "NYC-USDC")
        # Bids sorted descending, asks sorted ascending, scaled by 1e8 / 1e6
        self.assertEqual(msg.content["bids"], [[470.18, 0.5], [469.77, 1.2]])
        self.assertEqual(msg.content["asks"], [[472.71, 0.3], [473.03, 0.8]])

    async def test_dynamic_subscribe_and_unsubscribe_trading_pair(self) -> None:
        # Disconnected -> returns False cleanly
        self.assertFalse(await self.ob_ds.subscribe_to_trading_pair("NYC-USDC"))
        self.assertFalse(await self.ob_ds.unsubscribe_from_trading_pair("NYC-USDC"))

        sent_payloads: List[Dict[str, Any]] = []

        class _FakeWS:
            async def send(self, req: Any) -> None:
                sent_payloads.append(req.payload)

        self.ob_ds._ws_assistant = _FakeWS()  # type: ignore[assignment]
        self.assertTrue(await self.ob_ds.unsubscribe_from_trading_pair("MIAMI-USDC"))
        self.assertNotIn("MIAMI-USDC", self.ob_ds._trading_pairs)
        self.assertEqual(sent_payloads[-1]["type"], "unsubscribe")
        self.assertEqual(len(sent_payloads[-1]["channels"]), 4)

        self.assertTrue(await self.ob_ds.subscribe_to_trading_pair("MIAMI-USDC"))
        self.assertIn("MIAMI-USDC", self.ob_ds._trading_pairs)
        self.assertEqual(sent_payloads[-1]["type"], "subscribe")
        self.assertEqual(sent_payloads[-1]["channels"][0], {"channel": "orderbook", "market_id": 65540})

    async def test_orderbook_rest_funding_snapshot_and_ws_lifecycle(self) -> None:
        class _FakeRest:
            async def execute_request(self, url: str, **kwargs: Any) -> Any:
                if url.endswith("/v1/markets/65537/funding"):
                    return {
                        "fundingRate": "8000",
                        "lastFundingTimestamp": 1791997929000,
                        "fundingIntervalSecs": 3600,
                    }
                if url.endswith("/v1/markets/65537"):
                    return SAMPLE_MARKETS[0]
                if url.endswith("/v1/markets/65537/orderbook"):
                    return {
                        "bids": [{"price": "47018000000", "size": "500000"}],
                        "asks": [{"price": "47271000000", "size": "300000"}],
                    }
                if url.endswith("/v1/node/info"):
                    return {"block_timestamp": 1792000000}
                raise AssertionError(f"Unexpected URL: {url}")

        ws_sent: List[Any] = []
        ws_connected: List[Dict[str, Any]] = []

        class _FakeWS:
            async def connect(self, **kwargs: Any) -> None:
                ws_connected.append(kwargs)

            async def send(self, req: Any) -> None:
                ws_sent.append(req.payload)

        self.ob_ds._api_factory.get_rest_assistant = AsyncMock(return_value=_FakeRest())  # type: ignore[method-assign]
        self.ob_ds._api_factory.get_ws_assistant = AsyncMock(return_value=_FakeWS())  # type: ignore[method-assign]

        funding = await self.ob_ds.get_funding_info("NYC-USDC")
        self.assertEqual(funding.trading_pair, "NYC-USDC")
        self.assertEqual(funding.index_price, Decimal("472.6"))
        self.assertEqual(funding.mark_price, Decimal("473.64"))
        self.assertEqual(funding.rate, Decimal("0.000008"))

        snap = await self.ob_ds._order_book_snapshot("NYC-USDC")
        self.assertEqual(snap.type, OrderBookMessageType.SNAPSHOT)
        self.assertEqual(snap.content["bids"], [[470.18, 0.5]])

        # Diff parser delegates to snapshot replacement
        diff_q: asyncio.Queue = asyncio.Queue()
        await self.ob_ds._parse_order_book_diff_message(
            {"market_id": 65537, "bids": [{"price": "47000000000", "size": "100000"}], "asks": []},
            diff_q,
        )
        self.assertEqual(diff_q.get_nowait().type, OrderBookMessageType.SNAPSHOT)

        ws = await self.ob_ds._connected_websocket_assistant()
        self.assertEqual(ws_connected[0]["ws_url"], CONSTANTS.WSS_URLS[CONSTANTS.TESTNET_DOMAIN])
        await self.ob_ds._subscribe_channels(ws)
        self.assertEqual(ws_sent[-1]["type"], "subscribe")
        self.assertEqual(len(ws_sent[-1]["channels"]), 8)

        # User stream connect, subscribe, and heartbeat ping
        self.user_ds._api_factory.get_ws_assistant = AsyncMock(return_value=_FakeWS())  # type: ignore[method-assign]
        u_ws = await self.user_ds._connected_websocket_assistant()
        await self.user_ds._subscribe_channels(u_ws)
        await self.user_ds._send_ping(u_ws)
        self.assertEqual(self.user_ds.account_id, 12)
        self.assertEqual(ws_sent[-2]["type"], "subscribe")
        self.assertEqual(ws_sent[-1], {"type": "ping"})

        # Web utils helpers
        self.assertEqual(web_utils.wss_url(CONSTANTS.DEFAULT_DOMAIN), CONSTANTS.WSS_URLS[CONSTANTS.DEFAULT_DOMAIN])
        with self.assertRaises(ValueError):
            web_utils.chain_id_for_domain("invalid_domain")
        self.assertIsNotNone(web_utils.create_throttler())

    async def test_ws_trade_funding_oracle_and_pong_routing(self) -> None:
        fill_msg = {
            "type": "fill",
            "market_id": 65537,
            "price": "47260000000",
            "size": "100000",
            "taker_order_id": 42,
            "maker_order_id": 38,
            "taker_account_id": 12,
            "maker_account_id": 3,
            "taker_side": "Long",
            "taker_fee": "47260",
            "maker_fee": "4726",
            "tx_hash": "9dd57899abc",
        }
        self.assertEqual(
            self.ob_ds._channel_originating_message(fill_msg),
            self.ob_ds._trade_messages_queue_key,
        )
        trade_q: asyncio.Queue = asyncio.Queue()
        await self.ob_ds._parse_trade_message(fill_msg, trade_q)
        trade_obm = trade_q.get_nowait()
        self.assertEqual(trade_obm.type, OrderBookMessageType.TRADE)
        self.assertEqual(trade_obm.content["price"], 472.6)
        self.assertEqual(trade_obm.content["amount"], 0.1)
        self.assertEqual(trade_obm.content["trade_id"], "9dd57899abc")

        funding_msg = {
            "type": "fundingUpdate",
            "market_id": 65537,
            "funding_rate": "8000",
            "last_funding_timestamp": 1791997929879,
        }
        self.assertEqual(
            self.ob_ds._channel_originating_message(funding_msg),
            self.ob_ds._funding_info_messages_queue_key,
        )
        funding_q: asyncio.Queue = asyncio.Queue()
        await self.ob_ds._parse_funding_info_message(funding_msg, funding_q)
        f_update: FundingInfoUpdate = funding_q.get_nowait()
        self.assertEqual(f_update.trading_pair, "NYC-USDC")
        self.assertEqual(f_update.rate, Decimal("0.000008"))
        self.assertEqual(f_update.next_funding_utc_timestamp, (1791997929879 // 1000) + 3600)

        oracle_msg = {
            "type": "oraclePriceUpdate",
            "market_id": 65537,
            "price": "47500000000",
            "previous_price": "47260000000",
            "positions_updated": 14,
            "valid_until": 1900000500,
        }
        self.assertEqual(
            self.ob_ds._channel_originating_message(oracle_msg),
            self.ob_ds._funding_info_messages_queue_key,
        )
        await self.ob_ds._parse_funding_info_message(oracle_msg, funding_q)
        o_update: FundingInfoUpdate = funding_q.get_nowait()
        self.assertEqual(o_update.index_price, Decimal("475"))
        self.assertEqual(self.connector.get_cached_market_info("NYC-USDC")["oraclePrice"], "47500000000")

        # Pong heartbeat should be ignored
        self.assertEqual(self.ob_ds._channel_originating_message({"type": "pong", "blockHeight": 100}), "")

    async def test_user_stream_subscription_and_filtering(self) -> None:
        sub_payload = self.user_ds.build_subscribe_payload()
        self.assertEqual(sub_payload["type"], "subscribe")
        self.assertEqual(
            sub_payload["channels"],
            [
                {"channel": "orders", "account_id": 12},
                {"channel": "fills", "account_id": 12},
                {"channel": "liquidations", "account_id": 12},
            ],
        )

        q: asyncio.Queue = asyncio.Queue()
        await self.user_ds._process_event_message({"type": "pong", "blockHeight": 123}, q)
        self.assertTrue(q.empty())

        placed = {"type": "orderPlaced", "order_id": 42, "account_id": 12, "market_id": 65537}
        await self.user_ds._process_event_message(placed, q)
        self.assertEqual(q.get_nowait(), placed)


class TestParclV4DerivativeOrdersEventsAndOracleGate(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.connector = ParclV4PerpetualDerivative(
            parcl_v4_perpetual_account_id=27,
            parcl_v4_perpetual_agent_private_key=RFC8032_TV1_SEED,
            trading_pairs=["NYC-USDC", "MIAMI-USDC"],
            domain=CONSTANTS.TESTNET_DOMAIN,
        )
        self.connector._set_current_timestamp(1_792_000_000.0)
        self.connector._initialize_trading_pair_symbols_from_exchange_info(SAMPLE_MARKETS)

    async def test_non_trading_default_configuration_instantiation(self) -> None:
        """Verify connector instantiates cleanly with Hummingbot settings.py default non-trading kwargs."""
        readonly = ParclV4PerpetualDerivative(
            parcl_v4_perpetual_account_id="",
            parcl_v4_perpetual_agent_private_key="",
            trading_pairs=[],
            trading_required=False,
            balance_asset_limit={},
            rate_limits_share_pct=Decimal("100"),
            domain=CONSTANTS.TESTNET_DOMAIN,
        )
        self.assertEqual(readonly.name, CONSTANTS.TESTNET_DOMAIN)
        self.assertIsNone(readonly.authenticator)
        self.assertFalse(readonly.is_trading_required)
        readonly._api_get = AsyncMock(return_value={"tiers": []})  # type: ignore[method-assign]
        await readonly._update_trading_fees()
        self.assertEqual(readonly._fee_tiers, [])

        # Verify OTHER_DOMAINS_KEYS exposes a distinct testnet config map
        self.assertEqual(utils.KEYS.connector, CONSTANTS.DEFAULT_DOMAIN)
        self.assertEqual(utils.OTHER_DOMAINS_KEYS[CONSTANTS.TESTNET_DOMAIN].connector, CONSTANTS.TESTNET_DOMAIN)

    def test_place_order_payload_omits_defaulted_fields(self) -> None:
        """
        Defaulted non-null fields (`margin_mode`, `leverage`) MUST be omitted when
        using defaults (never sent as null, which causes HTTP 400 on the validator).
        """
        tx = self.connector.build_place_order_transaction(
            market_id=65537,
            trade_type=TradeType.BUY,
            order_type=OrderType.LIMIT_MAKER,
            amount=Decimal("0.1"),
            price=Decimal("470.18"),
            position_action=PositionAction.OPEN,
            trading_pair="NYC-USDC",
        )
        body = tx["PlaceOrder"]
        self.assertEqual(body["account_id"], 27)
        self.assertEqual(body["market_id"], 65537)
        self.assertEqual(body["side"], "Long")
        self.assertEqual(body["order_type"], "Limit")
        self.assertEqual(body["price"], 47_018_000_000)
        self.assertEqual(body["size"], 100_000)
        self.assertIsNone(body["trigger_price"])
        self.assertFalse(body["reduce_only"])
        self.assertTrue(body["post_only"])
        self.assertEqual(body["time_in_force"], "GTC")
        self.assertIsNone(body["take_profit"])
        self.assertIsNone(body["stop_loss"])
        # Crucial protocol invariant: omitted when defaulted
        self.assertNotIn("margin_mode", body)
        self.assertNotIn("leverage", body)

    def test_place_order_isolated_only_market_and_explicit_leverage(self) -> None:
        """Markets with `isolatedOnly: true` must send `margin_mode: 'Isolated'`."""
        tx = self.connector.build_place_order_transaction(
            market_id=65540,
            trade_type=TradeType.SELL,
            order_type=OrderType.MARKET,
            amount=Decimal("0.5"),
            price=Decimal("0"),
            position_action=PositionAction.CLOSE,
            trading_pair="MIAMI-USDC",
            leverage=3,
        )
        body = tx["PlaceOrder"]
        self.assertEqual(body["side"], "Short")
        self.assertEqual(body["order_type"], "Market")
        self.assertEqual(body["price"], 0)
        self.assertEqual(body["size"], 500_000)
        self.assertTrue(body["reduce_only"])
        self.assertFalse(body["post_only"])
        self.assertEqual(body["time_in_force"], "IOC")
        self.assertEqual(body["margin_mode"], "Isolated")
        self.assertEqual(body["leverage"], 3)

    def test_cancel_order_and_cancel_all_payloads(self) -> None:
        self.assertEqual(
            self.connector.build_cancel_order_transaction("12345"),
            {"CancelOrder": {"order_id": 12345}},
        )
        self.assertEqual(
            self.connector.build_cancel_all_orders_transaction(market_id=65537),
            {"CancelAllOrders": {"account_id": 27, "market_id": 65537}},
        )
        self.assertEqual(
            self.connector.build_cancel_all_orders_transaction(market_id=None),
            {"CancelAllOrders": {"account_id": 27, "market_id": None}},
        )

    def test_tx_execution_response_parsing_camel_and_snake_case(self) -> None:
        # Real Rust validator camelCase wire format with OrderPlaced + Fill + OrderCanceled
        validator_resp = {
            "finalizedHeight": "69501878",
            "status": "success",
            "hash": "0xdeadbeef",
            "events": [
                {
                    "OrderPlaced": {
                        "order_id": 12345,
                        "account_id": 27,
                        "market_id": 65537,
                        "side": "Long",
                        "price": 44648000000,
                        "size": 100000,
                    }
                },
                {
                    "Fill": {
                        "market_id": 65537,
                        "price": 44648000000,
                        "size": 50000,
                        "taker_order_id": 12345,
                        "maker_order_id": 12300,
                        "taker_account_id": 27,
                        "maker_account_id": 5,
                        "taker_side": "Long",
                        "taker_fee": 22324,
                        "maker_fee": -4465,
                        "taker_realized_pnl": 0,
                        "maker_realized_pnl": 0,
                    }
                },
                {
                    "OrderCanceled": {
                        "order_id": 12345,
                        "account_id": 27,
                        "market_id": 65537,
                        "reason": "UserRequested",
                    }
                },
            ],
        }
        parsed = ParclV4PerpetualDerivative.parse_tx_execution_response(validator_resp)
        self.assertEqual(parsed["status"], "success")
        self.assertEqual(parsed["finalized_height"], "69501878")
        self.assertEqual(len(parsed["order_placed"]), 1)
        self.assertEqual(parsed["order_placed"][0]["order_id"], 12345)
        self.assertEqual(len(parsed["fills"]), 1)
        self.assertEqual(parsed["fills"][0]["maker_fee"], -4465)
        self.assertEqual(len(parsed["order_canceled"]), 1)
        self.assertEqual(parsed["order_canceled"][0]["reason"], "UserRequested")

        # Failed response (snake_case docs format)
        failed_resp = {
            "finalized_height": None,
            "status": "failed",
            "hash": "0x0000",
            "events": [],
            "error": "rate limit exceeded",
            "error_code": "KnownSignerNotReady",
            "retry_after_ms": 1000,
        }
        parsed_fail = ParclV4PerpetualDerivative.parse_tx_execution_response(failed_resp)
        self.assertEqual(parsed_fail["status"], "failed")
        self.assertIsNone(parsed_fail["finalized_height"])
        self.assertEqual(parsed_fail["error_code"], "KnownSignerNotReady")
        self.assertEqual(parsed_fail["retry_after_ms"], 1000)

    def test_maker_rebate_fill_attribution(self) -> None:
        """Verify maker fills correctly pick maker_order_id and negative rebate fee."""
        order = InFlightOrder(
            client_order_id="HBOT-1",
            trading_pair="NYC-USDC",
            order_type=OrderType.LIMIT_MAKER,
            trade_type=TradeType.SELL,
            amount=Decimal("0.1"),
            creation_timestamp=1_792_000_000.0,
            price=Decimal("446.48"),
            exchange_order_id="12300",
            position=PositionAction.OPEN,
        )
        self.connector._order_tracker.start_tracking_order(order)
        self.connector._exchange_order_id_to_client_id["12300"] = "HBOT-1"

        # Account 27 is the MAKER on this fill
        fill_event = {
            "market_id": 65537,
            "price": "44648000000",
            "size": "100000",
            "taker_order_id": 99999,
            "maker_order_id": 12300,
            "taker_account_id": 5,
            "maker_account_id": 27,
            "taker_side": "Long",
            "taker_fee": "22324",
            "maker_fee": "-4465",
            "timestamp": 1791564022973,
            "tx_hash": "0xabc123",
        }
        trade_update = self.connector._process_fill_event(fill_event)
        self.assertIsNotNone(trade_update)
        self.assertFalse(trade_update.is_taker)
        self.assertEqual(trade_update.client_order_id, "HBOT-1")
        self.assertEqual(trade_update.fill_price, Decimal("446.48"))
        self.assertEqual(trade_update.fill_base_amount, Decimal("0.1"))
        self.assertEqual(trade_update.fee.flat_fees[0].amount, Decimal("-0.004465"))

    def test_fail_closed_oracle_health_gating(self) -> None:
        """
        Opening orders must fail closed whenever oracleStatus != 'Active',
        oracleValidUntil is expired, or market metadata is missing.
        """
        # Healthy Active oracle -> passes
        self.connector.check_oracle_health_for_order(
            "NYC-USDC",
            position_action=PositionAction.OPEN,
            now_sec=1800000000,
        )

        # Missing market metadata -> fail-closed
        with self.assertRaises(ValueError):
            self.connector.check_oracle_health_for_order(
                "UNKNOWN-USDC",
                position_action=PositionAction.OPEN,
            )

        # Expired validity window -> fail-closed even if status string says Active
        with self.assertRaises(ValueError):
            self.connector.check_oracle_health_for_order(
                "NYC-USDC",
                position_action=PositionAction.OPEN,
                now_sec=1900000001,
            )

        # Stale oracle -> opening blocked, reduce-only close allowed
        self.connector._market_info_cache["NYC-USDC"]["oracleStatus"] = "Stale"
        with self.assertRaises(ValueError):
            self.connector.check_oracle_health_for_order(
                "NYC-USDC",
                position_action=PositionAction.OPEN,
                now_sec=1800000000,
            )
        self.connector.check_oracle_health_for_order(
            "NYC-USDC",
            position_action=PositionAction.CLOSE,
            reduce_only=True,
            now_sec=1800000000,
        )

        # Halted oracle -> both opening and closing blocked
        self.connector._market_info_cache["NYC-USDC"]["oracleStatus"] = "Halted"
        with self.assertRaises(ValueError):
            self.connector.check_oracle_health_for_order(
                "NYC-USDC",
                position_action=PositionAction.OPEN,
            )
        with self.assertRaises(ValueError):
            self.connector.check_oracle_health_for_order(
                "NYC-USDC",
                position_action=PositionAction.CLOSE,
                reduce_only=True,
            )

    async def test_chain_id_pinning_rejects_mismatch(self) -> None:
        class _FakeRestAssistant:
            async def execute_request(self, **kwargs: Any) -> Dict[str, Any]:
                return {"chain_id": "parcl-v4:mainnet:chain-1", "capabilities": {}}

        with self.assertRaises(ValueError):
            await web_utils.verify_node_chain_id(
                _FakeRestAssistant(),
                domain=CONSTANTS.TESTNET_DOMAIN,
            )

    async def test_trading_rules_balances_and_positions_update(self) -> None:
        rules = await self.connector._format_trading_rules(SAMPLE_MARKETS)
        by_pair = {r.trading_pair: r for r in rules}
        self.assertEqual(by_pair["NYC-USDC"].min_price_increment, Decimal("0.01"))
        self.assertEqual(by_pair["MIAMI-USDC"].min_price_increment, Decimal("0.05"))
        self.assertEqual(by_pair["NYC-USDC"].min_base_amount_increment, Decimal("0.000001"))

        async def _fake_api_get(path_url: str, **kwargs: Any) -> Any:
            if path_url == "/v1/accounts/27":
                return {
                    "accountId": 27,
                    "collateral": "250000000",
                    "availableCollateral": "152480000",
                    "prclBalance": "10000000",
                    "feeTierVolume30d": 37581522814,
                }
            if path_url == "/v1/accounts/27/positions":
                return [
                    {
                        "marketId": 65537,
                        "side": "Long",
                        "size": "2000000",
                        "entryPrice": "47410000000",
                        "unrealizedPnl": "-3000000",
                        "cumulativeFunding": "0",
                        "lastOraclePrice": "47260000000",
                        "openedAt": 1791288436985,
                        "margin_mode": "Cross",
                        "leverage": 10,
                        "isolated_margin": "0",
                        "tierGrandfathered": False,
                    }
                ]
            raise AssertionError(f"Unexpected path: {path_url}")

        self.connector._api_get = _fake_api_get  # type: ignore[method-assign]
        await self.connector._update_balances()
        await self.connector._update_positions()

        self.assertEqual(self.connector._account_balances["USDC"], Decimal("250"))
        self.assertEqual(self.connector._account_available_balances["USDC"], Decimal("152.48"))
        self.assertEqual(self.connector._account_balances["PRCL"], Decimal("10"))

        pos_key = self.connector._perpetual_trading.position_key("NYC-USDC", PositionSide.LONG)
        pos = self.connector._perpetual_trading.account_positions[pos_key]
        self.assertEqual(pos.amount, Decimal("2"))
        self.assertEqual(pos.entry_price, Decimal("474.1"))
        self.assertEqual(pos.unrealized_pnl, Decimal("-3"))
        self.assertEqual(pos.leverage, Decimal("10"))

    async def test_leverage_position_mode_order_status_and_funding(self) -> None:
        ok, msg = await self.connector._set_trading_pair_leverage("NYC-USDC", 5)
        self.assertTrue(ok)
        self.assertEqual(msg, "")
        bad_ok, _ = await self.connector._set_trading_pair_leverage("NYC-USDC", 50)
        self.assertFalse(bad_ok)

        mode_ok, _ = await self.connector._trading_pair_position_mode_set(PositionMode.ONEWAY, "NYC-USDC")
        self.assertTrue(mode_ok)
        hedge_ok, _ = await self.connector._trading_pair_position_mode_set(PositionMode.HEDGE, "NYC-USDC")
        self.assertFalse(hedge_ok)

        async def _fake_api_get(path_url: str, **kwargs: Any) -> Any:
            if path_url == "/v1/accounts/27/orders":
                return [
                    {
                        "orderId": 55501,
                        "originalSize": "100000",
                        "remainingSize": "40000",
                        "timestamp": 1792000001000,
                    }
                ]
            if path_url == "/v1/accounts/27/positions":
                return []
            if path_url == "/v1/markets/65537/funding":
                return {"fundingRate": "8000", "lastFundingTimestamp": 1791997929000}
            if path_url == "/v1/markets/65537/trades":
                return []
            if path_url == "/v1/markets":
                return SAMPLE_MARKETS
            raise AssertionError(f"Unexpected path: {path_url}")

        self.connector._api_get = _fake_api_get  # type: ignore[method-assign]
        tracked = InFlightOrder(
            client_order_id="HBOT-STATUS-1",
            trading_pair="NYC-USDC",
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            amount=Decimal("0.1"),
            creation_timestamp=1_792_000_000.0,
            price=Decimal("470.18"),
            exchange_order_id="55501",
        )
        status_update = await self.connector._request_order_status(tracked)
        self.assertEqual(status_update.new_state, OrderState.PARTIALLY_FILLED)

        # Initial startup baseline poll records lastFundingTimestamp without emitting a payment;
        # a subsequent poll with no new settlement returns (0, -1, -1).
        ts_sec, rate, payment = await self.connector._fetch_last_fee_payment("NYC-USDC")
        self.assertEqual((ts_sec, rate, payment), (1791997929.0, Decimal("-1"), Decimal("-1")))
        self.connector._last_funding_fee_payment_ts["NYC-USDC"] = ts_sec
        self.assertEqual(
            await self.connector._fetch_last_fee_payment("NYC-USDC"),
            (0, Decimal("-1"), Decimal("-1")),
        )

        prices = await self.connector.get_last_traded_prices(["NYC-USDC"])
        self.assertEqual(prices["NYC-USDC"], 473.64)
        self.assertEqual(await self.connector._get_last_traded_price("NYC-USDC"), 473.64)

        # Verify connector metadata properties and helpers
        self.assertEqual(self.connector.client_order_id_max_length, CONSTANTS.MAX_ORDER_ID_LEN)
        self.assertEqual(self.connector.client_order_id_prefix, CONSTANTS.BROKER_ID)
        self.assertEqual(self.connector.trading_rules_request_path, CONSTANTS.MARKETS_PATH_URL)
        self.assertEqual(self.connector.trading_pairs_request_path, CONSTANTS.MARKETS_PATH_URL)
        self.assertEqual(self.connector.check_network_request_path, CONSTANTS.NODE_INFO_PATH_URL)
        self.assertTrue(self.connector.is_cancel_request_in_exchange_synchronous)
        self.assertEqual(self.connector.funding_fee_poll_interval, CONSTANTS.FUNDING_FEE_POLL_INTERVAL)
        self.assertEqual(self.connector.supported_order_types(), [OrderType.LIMIT, OrderType.LIMIT_MAKER, OrderType.MARKET])
        self.assertEqual(self.connector.supported_position_modes(), [PositionMode.ONEWAY])
        self.assertEqual(self.connector.get_buy_collateral_token("NYC-USDC"), "USDC")
        self.assertEqual(self.connector.get_sell_collateral_token("NYC-USDC"), "USDC")
        self.assertTrue(self.connector._is_request_exception_related_to_time_synchronizer(Exception("invalid nonce")))
        self.assertTrue(self.connector._is_order_not_found_during_status_update_error(Exception("order not found")))
        self.assertTrue(self.connector._is_order_not_found_during_cancelation_error(Exception("unknown order")))
        self.assertEqual(await self.connector._all_trade_updates_for_order(tracked), [])
        self.assertIsInstance(self.connector._create_order_book_data_source(), ParclV4PerpetualAPIOrderBookDataSource)
        self.assertIsInstance(self.connector._create_user_stream_data_source(), ParclV4PerpetualAPIUserStreamDataSource)
        self.assertIsNotNone(
            self.connector._get_fee(
                base_currency="NYC",
                quote_currency="USDC",
                order_type=OrderType.LIMIT_MAKER,
                order_side=TradeType.BUY,
                position_action=PositionAction.OPEN,
                amount=Decimal("1"),
                price=Decimal("470"),
            )
        )

    async def test_user_stream_event_listener_handles_orders_fills_and_liquidations(self) -> None:
        order = InFlightOrder(
            client_order_id="HBOT-US-1",
            trading_pair="NYC-USDC",
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            amount=Decimal("0.1"),
            creation_timestamp=1_792_000_000.0,
            price=Decimal("470.0"),
            exchange_order_id="77701",
            position=PositionAction.OPEN,
        )
        self.connector._order_tracker.start_tracking_order(order)
        self.connector._exchange_order_id_to_client_id["77701"] = "HBOT-US-1"

        self.connector._update_positions = AsyncMock()  # type: ignore[method-assign]
        self.connector._update_balances = AsyncMock()  # type: ignore[method-assign]

        events = [
            {"type": "orderPlaced", "order_id": 77701},
            {
                "type": "fill",
                "market_id": 65537,
                "price": "47000000000",
                "size": "50000",
                "taker_order_id": 77701,
                "maker_order_id": 88801,
                "taker_account_id": 27,
                "maker_account_id": 9,
                "taker_fee": "11750",
                "maker_fee": "0",
                "tx_hash": "0xfill1",
            },
            {"type": "orderCanceled", "order_id": 77701, "reason": "UserRequested"},
            {"type": "liquidation", "account_id": 27, "market_id": 65537},
        ]

        async def _fake_iter():
            for ev in events:
                yield ev

        self.connector._iter_user_event_queue = _fake_iter  # type: ignore[method-assign]
        await self.connector._user_stream_event_listener()

        self.assertEqual(self.connector._update_positions.await_count, 2)
        self.assertEqual(self.connector._update_balances.await_count, 2)

    async def test_end_to_end_place_and_cancel_order_roundtrip(self) -> None:
        """Verify full _place_order -> RESTAssistant/Auth signing -> TxExecutionResponse -> _place_cancel flow."""
        posted_bodies: List[str] = []

        class _FakeRestAssistant:
            async def execute_request(self, **kwargs: Any) -> Dict[str, Any]:
                return {
                    "chain_id": "parcl-v4:devnet:chain-2",
                    "capabilities": {"accountScopedCancelAll": True},
                }

        self.connector._web_assistants_factory.get_rest_assistant = AsyncMock(  # type: ignore[method-assign]
            return_value=_FakeRestAssistant()
        )

        async def _fake_api_post(
            path_url: str,
            data: Dict[str, Any],
            is_auth_required: bool = False,
            **kwargs: Any,
        ) -> Dict[str, Any]:
            self.assertEqual(path_url, "/v1/tx")
            self.assertTrue(is_auth_required)
            # Simulate Hummingbot's RESTAssistant.execute_request_and_get_response -> auth.rest_authenticate
            req = RESTRequest(
                method=RESTMethod.POST,
                url=web_utils.private_rest_url(path_url, domain=self.connector.domain),
                data=json.dumps(data),
                is_auth_required=is_auth_required,
            )
            authed = await self.connector._auth.rest_authenticate(req)
            self.assertIsInstance(authed.data, str)
            posted_bodies.append(authed.data)
            envelope = json.loads(authed.data)
            # Verify cryptographic Ed25519 signature on the exact submitted body
            msg = json.dumps(
                [envelope["chain_id"], envelope["transaction"], envelope["nonce"], envelope["timestamp"]],
                separators=(",", ":"),
            ).encode("utf-8")
            self.assertTrue(
                verify_ed25519_signature(bytes(envelope["signer"]), msg, bytes(envelope["signature"]))
            )
            if "PlaceOrder" in envelope["transaction"]:
                return {
                    "finalizedHeight": "69501880",
                    "status": "success",
                    "hash": "0xplacehash",
                    "events": [
                        {
                            "OrderPlaced": {
                                "order_id": 55501,
                                "account_id": 27,
                                "market_id": 65537,
                                "side": "Long",
                                "price": 47018000000,
                                "size": 100000,
                            }
                        }
                    ],
                }
            if "CancelOrder" in envelope["transaction"]:
                return {
                    "finalizedHeight": "69501881",
                    "status": "success",
                    "hash": "0xcancelhash",
                    "events": [
                        {
                            "OrderCanceled": {
                                "order_id": 55501,
                                "account_id": 27,
                                "market_id": 65537,
                                "reason": "UserRequested",
                            }
                        }
                    ],
                }
            raise AssertionError(f"Unexpected tx: {envelope['transaction']}")

        self.connector._api_post = _fake_api_post  # type: ignore[method-assign]

        exch_order_id, _ = await self.connector._place_order(
            order_id="HBOT-E2E-1",
            trading_pair="NYC-USDC",
            amount=Decimal("0.1"),
            trade_type=TradeType.BUY,
            order_type=OrderType.LIMIT_MAKER,
            price=Decimal("470.18"),
            position_action=PositionAction.OPEN,
        )
        self.assertEqual(exch_order_id, "55501")
        self.assertTrue(self.connector._chain_id_verified)

        tracked = InFlightOrder(
            client_order_id="HBOT-E2E-1",
            trading_pair="NYC-USDC",
            order_type=OrderType.LIMIT_MAKER,
            trade_type=TradeType.BUY,
            amount=Decimal("0.1"),
            creation_timestamp=1_792_000_000.0,
            price=Decimal("470.18"),
            exchange_order_id=exch_order_id,
        )
        canceled = await self.connector._place_cancel("HBOT-E2E-1", tracked)
        self.assertTrue(canceled)
        self.assertEqual(len(posted_bodies), 2)

    async def test_duplicate_fill_dedup_across_tx_ws_and_rest(self) -> None:
        """
        Verify POST /v1/tx Fill, WS fill (different local/emission timestamp & tx_hash),
        and REST /v1/markets/{id}/trades produce the exact same deterministic trade_id
        and never double-count executed_amount_base.
        """
        order = InFlightOrder(
            client_order_id="HBOT-DEDUP-1",
            trading_pair="NYC-USDC",
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            amount=Decimal("0.1"),
            creation_timestamp=1_792_000_000.0,
            price=Decimal("446.48"),
            exchange_order_id="12345",
            position=PositionAction.OPEN,
        )
        self.connector._order_tracker.start_tracking_order(order)
        self.connector._exchange_order_id_to_client_id["12345"] = "HBOT-DEDUP-1"

        # 1. Synchronous Fill from POST /v1/tx (integer price/size, no timestamp, 0x-prefixed hash)
        self.connector._set_current_timestamp(1_792_000_001.234)
        tx_fill = {
            "market_id": 65537,
            "price": 44648000000,
            "size": 50000,
            "taker_order_id": 12345,
            "maker_order_id": 12300,
            "taker_account_id": 27,
            "maker_account_id": 5,
            "taker_fee": 22324,
            "maker_fee": -4465,
        }
        tu_tx = self.connector._process_fill_event(tx_fill, tx_hash="0xdeadbeef")
        self.assertIsNotNone(tu_tx)

        # 2. Same fill arriving over WS later with wall-clock timestamp and stringified fields
        self.connector._set_current_timestamp(1_792_000_005.999)
        ws_fill = {
            "type": "fill",
            "market_id": 65537,
            "price": "44648000000",
            "size": "50000",
            "taker_order_id": 12345,
            "maker_order_id": 12300,
            "taker_account_id": 27,
            "maker_account_id": 5,
            "taker_fee": "22324",
            "maker_fee": "-4465",
            "timestamp": 1792000002456,
            "tx_hash": "deadbeef",
        }
        tu_ws = self.connector._process_fill_event(ws_fill)
        self.assertIsNotNone(tu_ws)

        # 3. Same fill recovered via REST /v1/markets/65537/trades (block timestamp, no tx_hash)
        async def _fake_trades_get(path_url: str, **kwargs: Any) -> Any:
            self.assertEqual(path_url, "/v1/markets/65537/trades")
            return [
                {
                    "price": "44648000000",
                    "size": "50000",
                    "side": "Long",
                    "timestamp": 1792000001000,
                    "taker_order_id": 12345,
                    "maker_order_id": 12300,
                    "taker_fee": "22324",
                    "maker_fee": "-4465",
                }
            ]

        self.connector._api_get = _fake_trades_get  # type: ignore[method-assign]
        rest_updates = await self.connector._all_trade_updates_for_order(order)
        self.assertEqual(len(rest_updates), 1)
        tu_rest = rest_updates[0]
        self.connector._order_tracker.process_trade_update(tu_rest)

        expected_id = "65537:12345:12300:44648000000:50000"
        self.assertEqual(tu_tx.trade_id, expected_id)
        self.assertEqual(tu_ws.trade_id, expected_id)
        self.assertEqual(tu_rest.trade_id, expected_id)
        # Dedup ensures the 0.05 fill was counted exactly ONCE
        self.assertEqual(order.executed_amount_base, Decimal("0.05"))
        self.assertEqual(len(order.order_fills), 1)

    async def test_fee_tier_updates_and_maker_rebate_estimation(self) -> None:
        """
        Verify _update_trading_fees fetches /v1/fee-tiers and _get_fee resolves
        assetClass + feeTierVolume30d (including negative maker rebates).
        """
        markets_with_crypto = list(SAMPLE_MARKETS) + [
            {
                "marketId": 65550,
                "name": "BTC",
                "status": "Active",
                "markPrice": "9000000000000",
                "oraclePrice": "9000000000000",
                "oracleStatus": "Active",
                "oracleValidUntil": 1899999999,
                "tickSize": "10000000",
                "assetClass": "Crypto",
                "priceBandBps": 500,
                "isolatedOnly": False,
            }
        ]
        self.connector._initialize_trading_pair_symbols_from_exchange_info(markets_with_crypto)
        await self.connector._format_trading_rules(markets_with_crypto)

        # Before fee tiers are fetched, fallback default fee is returned
        fallback_fee = self.connector._get_fee(
            base_currency="NYC",
            quote_currency="USDC",
            order_type=OrderType.LIMIT_MAKER,
            order_side=TradeType.BUY,
            position_action=PositionAction.OPEN,
            amount=Decimal("1"),
            price=Decimal("470"),
        )
        self.assertIsNotNone(fallback_fee)

        fee_tiers_payload = {
            "tier_count": 4,
            "tiers": [
                {"asset_class": "RealEstate", "min_volume_30d": 0, "maker_fee_bps": 1, "taker_fee_bps": 10},
                {"asset_class": "RealEstate", "min_volume_30d": 1_000_000_000_000, "maker_fee_bps": -2, "taker_fee_bps": 7},
                {"asset_class": "Crypto", "min_volume_30d": 0, "maker_fee_bps": 1, "taker_fee_bps": 5},
                {"asset_class": "Crypto", "min_volume_30d": 1_000_000_000_000, "maker_fee_bps": -1, "taker_fee_bps": 4},
            ],
        }

        async def _fake_api_get(path_url: str, **kwargs: Any) -> Any:
            if path_url == "/v1/fee-tiers":
                return fee_tiers_payload
            if path_url == "/v1/accounts/27":
                return {
                    "accountId": 27,
                    "collateral": "500000000",
                    "availableCollateral": "400000000",
                    "feeTierVolume30d": 1_500_000_000_000,
                }
            raise AssertionError(f"Unexpected path: {path_url}")

        self.connector._api_get = _fake_api_get  # type: ignore[method-assign]
        await self.connector._update_trading_fees()
        await self.connector._update_balances()

        # RealEstate at $1.5M volume -> -2 bps maker rebate, 7 bps taker
        re_maker_fee = self.connector._get_fee(
            base_currency="NYC",
            quote_currency="USDC",
            order_type=OrderType.LIMIT_MAKER,
            order_side=TradeType.BUY,
            position_action=PositionAction.OPEN,
            amount=Decimal("1"),
            price=Decimal("470"),
            is_maker=True,
        )
        re_taker_fee = self.connector._get_fee(
            base_currency="NYC",
            quote_currency="USDC",
            order_type=OrderType.MARKET,
            order_side=TradeType.BUY,
            position_action=PositionAction.OPEN,
            amount=Decimal("1"),
            price=Decimal("470"),
            is_maker=False,
        )
        self.assertEqual(re_maker_fee.percent, Decimal("-0.0002"))
        self.assertEqual(re_taker_fee.percent, Decimal("0.0007"))

        # Crypto at $1.5M volume -> -1 bps maker rebate, 4 bps taker
        crypto_maker_fee = self.connector._get_fee(
            base_currency="BTC",
            quote_currency="USDC",
            order_type=OrderType.LIMIT_MAKER,
            order_side=TradeType.SELL,
            position_action=PositionAction.OPEN,
            amount=Decimal("0.1"),
            price=Decimal("90000"),
            is_maker=True,
        )
        crypto_taker_fee = self.connector._get_fee(
            base_currency="BTC",
            quote_currency="USDC",
            order_type=OrderType.MARKET,
            order_side=TradeType.SELL,
            position_action=PositionAction.OPEN,
            amount=Decimal("0.1"),
            price=Decimal("90000"),
            is_maker=False,
        )
        self.assertEqual(crypto_maker_fee.percent, Decimal("-0.0001"))
        self.assertEqual(crypto_taker_fee.percent, Decimal("0.0004"))

        # Tier 0 volume -> positive RealEstate maker fee (+1 bp) and 10 bps taker
        self.connector._fee_tier_volume_30d = 0
        tier0_maker = self.connector._get_fee(
            base_currency="NYC",
            quote_currency="USDC",
            order_type=OrderType.LIMIT_MAKER,
            order_side=TradeType.BUY,
            position_action=PositionAction.OPEN,
            amount=Decimal("1"),
            price=Decimal("470"),
            is_maker=True,
        )
        self.assertEqual(tier0_maker.percent, Decimal("0.0001"))

    async def test_funding_payment_no_position_vs_open_position_and_direction(self) -> None:
        """
        Verify startup baseline prevents replaying pre-start settlements even
        before positions load, and verify subsequent settlements report exact
        on-chain cumulativeFunding deltas regardless of post-settlement size or
        oracle price changes.
        """
        funding_resp = {"fundingRate": "8000", "lastFundingTimestamp": 1791997929000}
        positions_resp: List[Dict[str, Any]] = [
            {
                "marketId": 65537,
                "side": "Long",
                "size": "1000000",
                "entryPrice": "47410000000",
                "unrealizedPnl": "0",
                "cumulativeFunding": "-15000",  # -$0.015000 already settled pre-start
                "lastOraclePrice": "47260000000",
                "openedAt": 1791990000000,
                "leverage": 5,
            }
        ]

        async def _fake_api_get(path_url: str, **kwargs: Any) -> Any:
            if path_url == "/v1/markets/65537/funding":
                return funding_resp
            if path_url == "/v1/accounts/27/positions":
                return positions_resp
            raise AssertionError(f"Unexpected path: {path_url}")

        self.connector._api_get = _fake_api_get  # type: ignore[method-assign]

        # 1. Cold start BEFORE _update_positions has run (fire_event_on_new=False in base):
        #    returns baseline timestamp with (-1, -1) and seeds cumulativeFunding=-0.015.
        ts0, rate0, pay0 = await self.connector._fetch_last_fee_payment("NYC-USDC")
        self.assertEqual((ts0, rate0, pay0), (1791997929.0, Decimal("-1"), Decimal("-1")))
        self.connector._last_funding_fee_payment_ts["NYC-USDC"] = ts0

        # After positions load, the SAME pre-start settlement must NOT replay.
        await self.connector._update_positions()
        self.assertEqual(
            await self.connector._fetch_last_fee_payment("NYC-USDC"),
            (0, Decimal("-1"), Decimal("-1")),
        )

        # 2. New settlement occurs AND trader doubles size + oracle moves before next poll:
        #    exact on-chain delta (-0.018780 - (-0.015000) = -0.003780) is reported,
        #    unaffected by the post-settlement size increase or oracle drift.
        funding_resp["lastFundingTimestamp"] = 1792001529000
        positions_resp[0]["size"] = "2000000"  # doubled AFTER settlement
        positions_resp[0]["lastOraclePrice"] = "50000000000"  # drifted AFTER settlement
        positions_resp[0]["cumulativeFunding"] = "-18780"  # exact -$0.003780 settled
        ts1, rate1, pay1 = await self.connector._fetch_last_fee_payment("NYC-USDC")
        self.assertEqual(ts1, 1792001529.0)
        self.assertEqual(rate1, Decimal("0.000008"))
        self.assertEqual(pay1, Decimal("-0.003780"))
        self.connector._last_funding_fee_payment_ts["NYC-USDC"] = ts1

        # 3. Duplicate poll for same settlement -> (0, -1, -1)
        self.assertEqual(
            await self.connector._fetch_last_fee_payment("NYC-USDC"),
            (0, Decimal("-1"), Decimal("-1")),
        )

        # 4. Flat account on new settlement -> advances timestamp, returns (0, -1, -1)
        positions_resp.clear()
        funding_resp["lastFundingTimestamp"] = 1792005129000
        self.assertEqual(
            await self.connector._fetch_last_fee_payment("NYC-USDC"),
            (0, Decimal("-1"), Decimal("-1")),
        )
        self.assertEqual(self.connector._last_funding_fee_payment_ts["NYC-USDC"], 1792005129.0)

        # 5. Newly opened Short position after settlement -> no payment emitted
        positions_resp[:] = [
            {
                "marketId": 65537,
                "side": "Short",
                "size": "2000000",
                "entryPrice": "47410000000",
                "unrealizedPnl": "0",
                "cumulativeFunding": "0",
                "lastOraclePrice": "47260000000",
                "openedAt": 1792008730000,  # 1s AFTER next settlement
                "leverage": 5,
            }
        ]
        funding_resp["lastFundingTimestamp"] = 1792008729000
        self.assertEqual(
            await self.connector._fetch_last_fee_payment("NYC-USDC"),
            (0, Decimal("-1"), Decimal("-1")),
        )

        # 6. Short receives positive funding on subsequent settlement (+0.007562 USDC)
        funding_resp["lastFundingTimestamp"] = 1792012329000
        positions_resp[0]["cumulativeFunding"] = "7562"
        ts_s, rate_s, pay_s = await self.connector._fetch_last_fee_payment("NYC-USDC")
        self.assertEqual(ts_s, 1792012329.0)
        self.assertEqual(rate_s, Decimal("0.000008"))
        self.assertEqual(pay_s, Decimal("0.007562"))
        self.assertGreater(pay_s, Decimal("0"))

    async def test_all_trade_updates_for_order_recovers_disconnected_fills(self) -> None:
        """
        Verify _all_trade_updates_for_order queries GET /v1/markets/{id}/trades,
        filters for our order as taker or maker, attributes fees accurately,
        and emits deterministic trade_ids.
        """
        order = InFlightOrder(
            client_order_id="HBOT-RECOVER-1",
            trading_pair="NYC-USDC",
            order_type=OrderType.LIMIT,
            trade_type=TradeType.BUY,
            amount=Decimal("0.3"),
            creation_timestamp=1_792_000_000.0,
            price=Decimal("470.00"),
            exchange_order_id="55501",
            position=PositionAction.OPEN,
        )

        async def _fake_api_get(path_url: str, **kwargs: Any) -> Any:
            self.assertEqual(path_url, "/v1/markets/65537/trades")
            return [
                # Unrelated fill
                {
                    "price": "47100000000",
                    "size": "100000",
                    "side": "Short",
                    "timestamp": 1792000001000,
                    "taker_order_id": 99001,
                    "maker_order_id": 99002,
                    "taker_fee": "47100",
                    "maker_fee": "0",
                },
                # Our order filled as TAKER (partial 0.1)
                {
                    "price": "47000000000",
                    "size": "100000",
                    "side": "Long",
                    "timestamp": 1792000002000,
                    "taker_order_id": 55501,
                    "maker_order_id": 44001,
                    "taker_fee": "32900",
                    "maker_fee": "-9400",
                },
                # Our order rested and filled as MAKER (remaining 0.2) with negative rebate
                {
                    "price": "47000000000",
                    "size": "200000",
                    "side": "Short",
                    "timestamp": 1792000003000,
                    "taker_order_id": 66001,
                    "maker_order_id": 55501,
                    "taker_fee": "65800",
                    "maker_fee": "-18800",
                },
            ]

        self.connector._api_get = _fake_api_get  # type: ignore[method-assign]
        updates = await self.connector._all_trade_updates_for_order(order)
        self.assertEqual(len(updates), 2)

        taker_upd, maker_upd = updates
        self.assertTrue(taker_upd.is_taker)
        self.assertEqual(taker_upd.trade_id, "65537:55501:44001:47000000000:100000")
        self.assertEqual(taker_upd.fill_base_amount, Decimal("0.1"))
        self.assertEqual(taker_upd.fill_price, Decimal("470"))
        self.assertEqual(taker_upd.fee.flat_fees[0].amount, Decimal("0.0329"))

        self.assertFalse(maker_upd.is_taker)
        self.assertEqual(maker_upd.trade_id, "65537:66001:55501:47000000000:200000")
        self.assertEqual(maker_upd.fill_base_amount, Decimal("0.2"))
        self.assertEqual(maker_upd.fill_price, Decimal("470"))
        self.assertEqual(maker_upd.fee.flat_fees[0].amount, Decimal("-0.0188"))


class TestParclV4PureMMStrategy(unittest.TestCase):
    def _make_strategy(
        self,
        net_position: Decimal = Decimal("0"),
        active_orders: Optional[List[Any]] = None,
        max_position_size: Decimal = Decimal("2.0"),
        order_amount: Decimal = Decimal("0.25"),
        min_order_size: Decimal = Decimal("0.01"),
    ) -> Any:
        from hummingbot.connector.derivative.position import Position
        from hummingbot.connector.trading_rule import TradingRule
        from scripts.parcl_v4_pure_mm import ParclV4PureMM, ParclV4PureMMConfig

        config = ParclV4PureMMConfig(
            exchange="parcl_v4_perpetual_testnet",
            trading_pair="NYC-USDC",
            order_amount=order_amount,
            max_position_size=max_position_size,
        )

        class _FakeConnector:
            def __init__(self) -> None:
                self.account_positions: Dict[str, Any] = {}
                if net_position != Decimal("0"):
                    side = PositionSide.LONG if net_position > Decimal("0") else PositionSide.SHORT
                    self.account_positions["NYC-USDC"] = Position(
                        trading_pair="NYC-USDC",
                        position_side=side,
                        unrealized_pnl=Decimal("0"),
                        entry_price=Decimal("472.60"),
                        amount=net_position,
                        leverage=Decimal("5"),
                    )
                self.trading_rules = {
                    "NYC-USDC": TradingRule(
                        trading_pair="NYC-USDC",
                        min_order_size=min_order_size,
                        min_price_increment=Decimal("0.01"),
                        min_base_amount_increment=Decimal("0.000001"),
                    )
                }

            def get_cached_market_info(self, trading_pair: str) -> Dict[str, Any]:
                return dict(SAMPLE_MARKETS[0])

            def get_price_by_type(self, trading_pair: str, price_type: Any) -> Decimal:
                return Decimal("472.60")

            def quantize_order_price(self, trading_pair: str, price: Decimal) -> Decimal:
                return price.quantize(Decimal("0.01"))

            def quantize_order_amount(self, trading_pair: str, amount: Decimal) -> Decimal:
                return amount.quantize(Decimal("0.000001"))

        strategy = ParclV4PureMM.__new__(ParclV4PureMM)
        strategy.connectors = {config.exchange: _FakeConnector()}
        strategy.config = config
        strategy._create_timestamp = 0.0
        strategy._leverage_initialized = True
        strategy.get_active_orders = lambda connector_name: list(active_orders or [])  # type: ignore[method-assign]
        return strategy

    def test_strategy_uses_strategy_v2_base_and_init_markets(self) -> None:
        from hummingbot.core.data_type.common import MarketDict
        from hummingbot.strategy.strategy_v2_base import StrategyV2Base, StrategyV2ConfigBase
        from scripts.parcl_v4_pure_mm import ParclV4PureMM, ParclV4PureMMConfig

        script_src = (REPO_ROOT / "scripts" / "parcl_v4_pure_mm.py").read_text(encoding="utf-8")
        self.assertNotIn("script_strategy_base", script_src)
        self.assertTrue(issubclass(ParclV4PureMM, StrategyV2Base))
        self.assertTrue(issubclass(ParclV4PureMMConfig, StrategyV2ConfigBase))

        cfg = ParclV4PureMMConfig(exchange="parcl_v4_perpetual_testnet", trading_pair="MIAMI-USDC")
        updated = cfg.update_markets(MarketDict({}))
        self.assertEqual(updated["parcl_v4_perpetual_testnet"], {"MIAMI-USDC"})

        ParclV4PureMM.init_markets(cfg)
        self.assertEqual(ParclV4PureMM.markets["parcl_v4_perpetual_testnet"], {"MIAMI-USDC"})

    def test_inventory_cap_clamps_quotes_including_open_orders_and_min_size(self) -> None:
        @dataclass
        class _OpenOrder:
            trading_pair: str
            is_buy: bool
            quantity: Decimal
            filled_quantity: Decimal = Decimal("NaN")

        # 1. Near long cap (pos=1.90, max=2.0, order_amount=0.25) -> bid clamped to 0.10
        strat = self._make_strategy(net_position=Decimal("1.90"))
        proposals = strat.create_proposal()
        by_side = {p.order_side: p for p in proposals}
        self.assertEqual(by_side[TradeType.BUY].amount, Decimal("0.10"))
        self.assertEqual(by_side[TradeType.SELL].amount, Decimal("0.25"))

        # 2. Active open buy order consumes capacity (pos=1.70 + open_buy=0.20 = 1.90 -> bid clamped to 0.10)
        strat_open = self._make_strategy(
            net_position=Decimal("1.70"),
            active_orders=[_OpenOrder("NYC-USDC", is_buy=True, quantity=Decimal("0.20"))],
        )
        by_side_open = {p.order_side: p for p in strat_open.create_proposal()}
        self.assertEqual(by_side_open[TradeType.BUY].amount, Decimal("0.10"))
        self.assertEqual(by_side_open[TradeType.SELL].amount, Decimal("0.25"))

        # 3. Partially filled open buy (qty=0.25, filled=0.10 -> 0.15 open; pos=1.75 -> 0.10 remaining)
        strat_partial = self._make_strategy(
            net_position=Decimal("1.75"),
            active_orders=[_OpenOrder("NYC-USDC", is_buy=True, quantity=Decimal("0.25"), filled_quantity=Decimal("0.10"))],
        )
        by_side_partial = {p.order_side: p for p in strat_partial.create_proposal()}
        self.assertEqual(by_side_partial[TradeType.BUY].amount, Decimal("0.10"))

        # 4. At cap via position + open buy (1.75 + 0.25 = 2.00) -> opening bid skipped completely
        strat_full = self._make_strategy(
            net_position=Decimal("1.75"),
            active_orders=[_OpenOrder("NYC-USDC", is_buy=True, quantity=Decimal("0.25"))],
        )
        by_side_full = {p.order_side: p for p in strat_full.create_proposal()}
        self.assertNotIn(TradeType.BUY, by_side_full)
        self.assertEqual(by_side_full[TradeType.SELL].amount, Decimal("0.25"))

        # 5. Clamped size below min_order_size (remaining 0.04 < min 0.05) -> bid skipped
        strat_min = self._make_strategy(
            net_position=Decimal("1.96"),
            min_order_size=Decimal("0.05"),
        )
        by_side_min = {p.order_side: p for p in strat_min.create_proposal()}
        self.assertNotIn(TradeType.BUY, by_side_min)
        self.assertEqual(by_side_min[TradeType.SELL].amount, Decimal("0.25"))

        # 6. Short side mirror (pos=-1.80, open_sell=0.10 -> effective short=1.90 -> ask clamped to 0.10)
        strat_short = self._make_strategy(
            net_position=Decimal("-1.80"),
            active_orders=[_OpenOrder("NYC-USDC", is_buy=False, quantity=Decimal("0.10"))],
        )
        by_side_short = {p.order_side: p for p in strat_short.create_proposal()}
        self.assertEqual(by_side_short[TradeType.SELL].amount, Decimal("0.10"))
        self.assertEqual(by_side_short[TradeType.BUY].amount, Decimal("0.25"))


if __name__ == "__main__":
    unittest.main()
