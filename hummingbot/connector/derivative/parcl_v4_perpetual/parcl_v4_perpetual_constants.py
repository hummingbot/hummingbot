from __future__ import annotations

from decimal import Decimal
import sys

from hummingbot.core.api_throttler.data_types import LinkedLimitWeightPair, RateLimit
from hummingbot.core.data_type.in_flight_order import OrderState

EXCHANGE_NAME = "parcl_v4_perpetual"
BROKER_ID = "HBOT"
MAX_ORDER_ID_LEN = 32

DEFAULT_DOMAIN = "parcl_v4_perpetual"
TESTNET_DOMAIN = "parcl_v4_perpetual_testnet"

# Validator REST API base URLs (live chain state + direct Agent Key /v1/tx submission)
REST_URLS = {
    DEFAULT_DOMAIN: "https://validator.v4.parcl.co",
    TESTNET_DOMAIN: "https://v4-api.dev.parcllabs.com",
}

# Indexed/hosted REST API base URLs (optional historical endpoints)
INDEXER_REST_URLS = {
    DEFAULT_DOMAIN: "https://api.v4.parcl.co",
    TESTNET_DOMAIN: "https://v4-rest-api.dev.parcllabs.com",
}

# Validator WebSocket URLs
WSS_URLS = {
    DEFAULT_DOMAIN: "wss://validator.v4.parcl.co/v1/ws",
    TESTNET_DOMAIN: "wss://v4-api.dev.parcllabs.com/v1/ws",
}

# Pinned chain IDs validated against GET /v1/node/info prior to signing
CHAIN_IDS = {
    DEFAULT_DOMAIN: "parcl-v4:mainnet:chain-1",
    TESTNET_DOMAIN: "parcl-v4:devnet:chain-2",
}

# Protocol fixed-point scales (see Parcl V4 REST & Transactions specs)
PRICE_DECIMALS = 8
SIZE_DECIMALS = 6
USDC_DECIMALS = 6
FUNDING_RATE_DECIMALS = 9

PRICE_SCALE = Decimal("1e8")
SIZE_SCALE = Decimal("1e6")
USDC_SCALE = Decimal("1e6")
FUNDING_RATE_SCALE = Decimal("1e9")
BPS_SCALE = Decimal("1e4")

QUOTE_ASSET = "USDC"

# Well-known example markets (runtime resolution is always dynamic from GET /v1/markets)
KNOWN_MARKET_EXAMPLES = {
    "NYC-USDC": 65537,
    "MIAMI-USDC": 65540,
}

# Validator REST API endpoints
NODE_INFO_PATH_URL = "/v1/node/info"
MARKETS_PATH_URL = "/v1/markets"
MARKET_PATH_URL = "/v1/markets/{market_id}"
ORDERBOOK_PATH_URL = "/v1/markets/{market_id}/orderbook"
FUNDING_PATH_URL = "/v1/markets/{market_id}/funding"
TRADES_PATH_URL = "/v1/markets/{market_id}/trades"
ORACLE_PATH_URL = "/v1/oracle/{market_id}"
FEE_TIERS_PATH_URL = "/v1/fee-tiers"
TREASURY_CONFIG_PATH_URL = "/v1/treasury-config"
ACCOUNT_PATH_URL = "/v1/accounts/{account_id}"
ACCOUNT_POSITIONS_PATH_URL = "/v1/accounts/{account_id}/positions"
ACCOUNT_ORDERS_PATH_URL = "/v1/accounts/{account_id}/orders"
ACCOUNT_RATE_LIMIT_PATH_URL = "/v1/accounts/{account_id}/rate-limit"
TX_PATH_URL = "/v1/tx"

# WebSocket subscription channels
WS_CHANNEL_ORDERBOOK = "orderbook"
WS_CHANNEL_TRADES = "trades"
WS_CHANNEL_FUNDING = "funding"
WS_CHANNEL_ORACLE = "oracleUpdates"
WS_CHANNEL_ORDERS = "orders"
WS_CHANNEL_FILLS = "fills"
WS_CHANNEL_LIQUIDATIONS = "liquidations"
WS_CHANNEL_POSITIONS = "positions"

# WebSocket message types
WS_MSG_ORDERBOOK_SNAPSHOT = "orderbookSnapshot"
WS_MSG_FILL = "fill"
WS_MSG_ORDER_PLACED = "orderPlaced"
WS_MSG_ORDER_CANCELED = "orderCanceled"
WS_MSG_FUNDING_UPDATE = "fundingUpdate"
WS_MSG_ORACLE_UPDATE = "oraclePriceUpdate"
WS_MSG_LIQUIDATION = "liquidation"
WS_MSG_PONG = "pong"

WS_HEARTBEAT_TIME_INTERVAL = 30.0
PING_TIMEOUT = 10.0

# Market & Oracle statuses
MARKET_STATUS_ACTIVE = "Active"
ORACLE_STATUS_ACTIVE = "Active"
ORACLE_STATUS_STALE = "Stale"
ORACLE_STATUS_HALTED = "Halted"

# Transaction statuses returned in TxExecutionResponse
TX_STATUS_SUCCESS = "success"
TX_STATUS_FAILED = "failed"
TX_STATUS_TIMEOUT = "timeout"

# Order state mapping
ORDER_STATE = {
    "open": OrderState.OPEN,
    "Open": OrderState.OPEN,
    "orderPlaced": OrderState.OPEN,
    "OrderPlaced": OrderState.OPEN,
    "partially_filled": OrderState.PARTIALLY_FILLED,
    "PartiallyFilled": OrderState.PARTIALLY_FILLED,
    "filled": OrderState.FILLED,
    "Filled": OrderState.FILLED,
    "canceled": OrderState.CANCELED,
    "Canceled": OrderState.CANCELED,
    "orderCanceled": OrderState.CANCELED,
    "OrderCanceled": OrderState.CANCELED,
    "failed": OrderState.FAILED,
    "Failed": OrderState.FAILED,
    "rejected": OrderState.FAILED,
    "Rejected": OrderState.FAILED,
}

# Validator CancelReason -> Hummingbot OrderState
CANCEL_REASON_ORDER_STATE = {
    "UserRequested": OrderState.CANCELED,
    "UserCanceled": OrderState.CANCELED,
    "SelfTradePrevention": OrderState.CANCELED,
    "IocExpired": OrderState.CANCELED,
    "Liquidation": OrderState.CANCELED,
    "VaultRedemption": OrderState.CANCELED,
    "InsufficientMargin": OrderState.CANCELED,
    "ReduceOnlyNoPosition": OrderState.CANCELED,
    "PositionClosed": OrderState.CANCELED,
    "MarketSettled": OrderState.CANCELED,
    "MarketIsolatedOnly": OrderState.CANCELED,
}

# Polling intervals (seconds)
ONE_SECOND = 1
FUNDING_FEE_POLL_INTERVAL = 120
UPDATE_ORDER_STATUS_MIN_INTERVAL = 10.0
MARKETS_UPDATE_INTERVAL = 30.0

# Rate limit pools
ALL_ENDPOINTS_LIMIT = "ALL_ENDPOINTS_LIMIT"
TX_LIMIT = "TX_LIMIT"
NO_LIMIT = sys.maxsize

RATE_LIMITS = [
    RateLimit(limit_id=ALL_ENDPOINTS_LIMIT, limit=100, time_interval=ONE_SECOND),
    RateLimit(limit_id=TX_LIMIT, limit=20, time_interval=ONE_SECOND),
    RateLimit(
        limit_id=NODE_INFO_PATH_URL,
        limit=100,
        time_interval=ONE_SECOND,
        linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)],
    ),
    RateLimit(
        limit_id=MARKETS_PATH_URL,
        limit=100,
        time_interval=ONE_SECOND,
        linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)],
    ),
    RateLimit(
        limit_id=MARKET_PATH_URL,
        limit=100,
        time_interval=ONE_SECOND,
        linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)],
    ),
    RateLimit(
        limit_id=ORDERBOOK_PATH_URL,
        limit=100,
        time_interval=ONE_SECOND,
        linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)],
    ),
    RateLimit(
        limit_id=FUNDING_PATH_URL,
        limit=100,
        time_interval=ONE_SECOND,
        linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)],
    ),
    RateLimit(
        limit_id=TRADES_PATH_URL,
        limit=100,
        time_interval=ONE_SECOND,
        linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)],
    ),
    RateLimit(
        limit_id=ORACLE_PATH_URL,
        limit=100,
        time_interval=ONE_SECOND,
        linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)],
    ),
    RateLimit(
        limit_id=FEE_TIERS_PATH_URL,
        limit=100,
        time_interval=ONE_SECOND,
        linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)],
    ),
    RateLimit(
        limit_id=ACCOUNT_PATH_URL,
        limit=100,
        time_interval=ONE_SECOND,
        linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)],
    ),
    RateLimit(
        limit_id=ACCOUNT_POSITIONS_PATH_URL,
        limit=100,
        time_interval=ONE_SECOND,
        linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)],
    ),
    RateLimit(
        limit_id=ACCOUNT_ORDERS_PATH_URL,
        limit=100,
        time_interval=ONE_SECOND,
        linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)],
    ),
    RateLimit(
        limit_id=ACCOUNT_RATE_LIMIT_PATH_URL,
        limit=100,
        time_interval=ONE_SECOND,
        linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)],
    ),
    RateLimit(
        limit_id=TX_PATH_URL,
        limit=20,
        time_interval=ONE_SECOND,
        linked_limits=[
            LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT),
            LinkedLimitWeightPair(TX_LIMIT),
        ],
    ),
]
