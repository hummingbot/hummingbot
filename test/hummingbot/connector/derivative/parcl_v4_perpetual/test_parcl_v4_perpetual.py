from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
import json
import logging
import os
from pathlib import Path
import sys
import types
from typing import Any, Dict, List, Optional, Tuple
import unittest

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
    _register_pkg("hummingbot.core.utils")
    _register_pkg("hummingbot.core.web_assistant")
    _register_pkg("hummingbot.core.web_assistant.connections")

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
            percent_token: Optional[str] = None,
            flat_fees: Optional[List[TokenAmount]] = None,
        ) -> "TradeFeeBase":
            return cls(
                percent=Decimal("0"),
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
        price: Decimal = Decimal("0")
        exchange_order_id: Optional[str] = None
        position: PositionAction = PositionAction.OPEN
        executed_amount_base: Decimal = Decimal("0")

        async def get_exchange_order_id(self) -> str:
            return str(self.exchange_order_id or "")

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
        message_type: OrderBookMessageType
        content: Dict[str, Any]
        timestamp: float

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
        _trade_messages_queue_key = "order_book_trade"

        def __init__(self, trading_pairs: List[str]) -> None:
            self._trading_pairs = trading_pairs

        @classmethod
        def logger(cls) -> logging.Logger:
            return logging.getLogger(cls.__name__)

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

        def track_order(self, order: InFlightOrder) -> None:
            self.all_fillable_orders[order.client_order_id] = order
            if order.exchange_order_id:
                self.all_fillable_orders_by_exchange_order_id[order.exchange_order_id] = order

        def process_order_update(self, update: OrderUpdate) -> None:
            self.order_updates.append(update)

        def process_trade_update(self, update: TradeUpdate) -> None:
            self.trade_updates.append(update)

    class _SimplePerpetualTrading:
        def __init__(self) -> None:
            self.account_positions: Dict[str, Position] = {}

        def position_key(self, trading_pair: str, side: PositionSide) -> str:
            return f"{trading_pair}:{side.value}"

        def set_position(self, pos_key: str, position: Position) -> None:
            self.account_positions[pos_key] = position

        def remove_position(self, pos_key: str) -> None:
            self.account_positions.pop(pos_key, None)

    class PerpetualDerivativePyBase:
        def __init__(self, client_config_map: Any) -> None:
            self._client_config_map = client_config_map
            self._throttler = AsyncThrottler(self.rate_limits_rules)
            self._time_synchronizer = TimeSynchronizer()
            self._auth = self.authenticator
            self._web_assistants_factory = self._create_web_assistants_factory()
            self._trading_pair_symbol_map: Any = None
            self._account_balances: Dict[str, Decimal] = {}
            self._account_available_balances: Dict[str, Decimal] = {}
            self._order_tracker = _SimpleOrderTracker()
            self._perpetual_trading = _SimplePerpetualTrading()
            self.current_timestamp: float = 1_792_000_000.0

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
RFC8032_TV1_SEED = "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
RFC8032_TV1_PUBKEY = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
RFC8032_TV1_SIG_EMPTY = (
    "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
    "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
)

RFC8032_TV2_SEED = "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb"
RFC8032_TV2_PUBKEY = "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c"
RFC8032_TV2_SIG_0X72 = (
    "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
    "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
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
        req = RESTRequest(method=RESTMethod.POST, url="https://v4-api.dev.parcllabs.com/v1/tx", data=tx, is_auth_required=True)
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
            client_config_map={},
            account_id=12,
            agent_private_key=RFC8032_TV1_SEED,
            trading_pairs=["NYC-USDC", "MIAMI-USDC"],
            use_testnet=True,
        )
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

        self.assertEqual(msg.message_type, OrderBookMessageType.SNAPSHOT)
        self.assertEqual(msg.trading_pair, "NYC-USDC")
        # Bids sorted descending, asks sorted ascending, scaled by 1e8 / 1e6
        self.assertEqual(msg.bids, [[470.18, 0.5], [469.77, 1.2]])
        self.assertEqual(msg.asks, [[472.71, 0.3], [473.03, 0.8]])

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
        self.assertEqual(trade_obm.message_type, OrderBookMessageType.TRADE)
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
            client_config_map={},
            account_id=27,
            agent_private_key=RFC8032_TV1_SEED,
            trading_pairs=["NYC-USDC", "MIAMI-USDC"],
            use_testnet=True,
        )
        self.connector._initialize_trading_pair_symbols_from_exchange_info(SAMPLE_MARKETS)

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
            price=Decimal("446.48"),
            exchange_order_id="12300",
            position=PositionAction.OPEN,
        )
        self.connector._order_tracker.track_order(order)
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

        pos = self.connector._perpetual_trading.account_positions["NYC-USDC:LONG"]
        self.assertEqual(pos.amount, Decimal("2"))
        self.assertEqual(pos.entry_price, Decimal("474.1"))
        self.assertEqual(pos.unrealized_pnl, Decimal("-3"))
        self.assertEqual(pos.leverage, Decimal("10"))

    async def test_end_to_end_place_and_cancel_order_roundtrip(self) -> None:
        """Verify full _place_order -> signed POST /v1/tx -> TxExecutionResponse -> _place_cancel flow."""
        posted_bodies: List[str] = []

        class _FakeRestAssistant:
            async def execute_request(self, **kwargs: Any) -> Dict[str, Any]:
                return {
                    "chain_id": "parcl-v4:devnet:chain-2",
                    "capabilities": {"accountScopedCancelAll": True},
                }

        self.connector._web_assistants_factory._rest_assistant = _FakeRestAssistant()  # type: ignore[attr-defined]

        async def _fake_api_post(path_url: str, data: str, **kwargs: Any) -> Dict[str, Any]:
            self.assertEqual(path_url, "/v1/tx")
            posted_bodies.append(data)
            envelope = json.loads(data)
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
            price=Decimal("470.18"),
            exchange_order_id=exch_order_id,
        )
        canceled = await self.connector._place_cancel("HBOT-E2E-1", tracked)
        self.assertTrue(canceled)
        self.assertEqual(len(posted_bodies), 2)


if __name__ == "__main__":
    unittest.main()
