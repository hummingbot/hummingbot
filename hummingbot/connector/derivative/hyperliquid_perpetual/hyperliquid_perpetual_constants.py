from hummingbot.core.api_throttler.data_types import LinkedLimitWeightPair, RateLimit
from hummingbot.core.data_type.in_flight_order import OrderState

EXCHANGE_NAME = "hyperliquid_perpetual"
BROKER_ID = "HBOT"
MAX_ORDER_ID_LEN = None
MIN_NOTIONAL_SIZE = 10
# Perp limitPx: at most 5 significant figures and at most PERP_MAX_PRICE_DECIMALS - szDecimals decimals
PERP_MAX_PRICE_DECIMALS = 6

# === Builder code support (HGP-87) ===
# Attach a Foundation builder code to mainnet orders (omitted on testnet/vault). The fee only takes
# effect if the user has approved this builder in Condor; otherwise it is 0 bps.
# See HyperliquidPerpetualDerivative._initialize_builder_fee.
BUILDER_SUPPORTED = True

# Foundation builder address (set BUILDER_SUPPORTED = False to omit the builder field entirely).
FOUNDATION_BUILDER_ADDRESS = "0x10BA451e6439Efc6a17dc20d21121Aa838100705"

# Per-order builder fee, in tenths of a basis point (10 = 1 bp = 0.01%). Only takes effect if the
# user has approved this builder in Condor; otherwise the effective fee is 0 bps.
FOUNDATION_BUILDER_FEE_TENTHS_BPS = 10

# Info-endpoint request type used to query a user's approved max builder fee for a builder.
MAX_BUILDER_FEE_TYPE = "maxBuilderFee"

MARKET_ORDER_SLIPPAGE = 0.05

DOMAIN = EXCHANGE_NAME
TESTNET_DOMAIN = "hyperliquid_perpetual_testnet"

PERPETUAL_BASE_URL = "https://api.hyperliquid.xyz"

TESTNET_BASE_URL = "https://api.hyperliquid-testnet.xyz"

PERPETUAL_WS_URL = "wss://api.hyperliquid.xyz/ws"

TESTNET_WS_URL = "wss://api.hyperliquid-testnet.xyz/ws"

FUNDING_RATE_UPDATE_INTERNAL_SECOND = 60

CURRENCY = "USD"

META_INFO = "meta"

ASSET_CONTEXT_TYPE = "metaAndAssetCtxs"
DEX_ASSET_CONTEXT_TYPE = "allPerpMetas"


TRADES_TYPE = "userFills"

ORDER_STATUS_TYPE = "orderStatus"

USER_STATE_TYPE = "clearinghouseState"
SPOT_USER_STATE_TYPE = "spotClearinghouseState"
USER_ABSTRACTION_TYPE = "userAbstraction"
# Info-endpoint request type listing the API/agent wallets a user has approved. Used at connect time to
# verify an api_wallet key is actually an approved agent of the account (#7866).
EXTRA_AGENTS_TYPE = "extraAgents"

SPOT_BALANCE_ABSTRACTION_MODES = {"unifiedAccount", "portfolioMargin"}

# yes
TICKER_PRICE_CHANGE_URL = "/info"
# yes
SNAPSHOT_REST_URL = "/info"

EXCHANGE_INFO_URL = "/info"

CANCEL_ORDER_URL = "/exchange"

CREATE_ORDER_URL = "/exchange"

ACCOUNT_TRADE_LIST_URL = "/info"

ORDER_URL = "/info"

ACCOUNT_INFO_URL = "/info"

POSITION_INFORMATION_URL = "/info"

SET_LEVERAGE_URL = "/exchange"

GET_LAST_FUNDING_RATE_PATH_URL = "/info"

PING_URL = "/info"

TRADES_ENDPOINT_NAME = "trades"
DEPTH_ENDPOINT_NAME = "l2Book"
FUNDING_INFO_ENDPOINT_NAME = "activeAssetCtx"


USER_ORDERS_ENDPOINT_NAME = "orderUpdates"
USEREVENT_ENDPOINT_NAME = "user"

# Order Statuses
# Every order status documented in https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint
# ("Query order status by oid or cloid"). A status missing here raises KeyError in the order update handlers.
ORDER_STATE = {
    "open": OrderState.OPEN,
    "resting": OrderState.OPEN,
    "filled": OrderState.FILLED,
    "canceled": OrderState.CANCELED,
    "rejected": OrderState.FAILED,
    "badAloPxRejected": OrderState.FAILED,
    "minTradeNtlRejected": OrderState.FAILED,
    "reduceOnlyCanceled": OrderState.CANCELED,
    "reduceOnlyRejected": OrderState.FAILED,
    "perpMarginRejected": OrderState.FAILED,
    "selfTradeCanceled": OrderState.CANCELED,
    "siblingFilledCanceled": OrderState.CANCELED,
    "delistedCanceled": OrderState.CANCELED,
    "liquidatedCanceled": OrderState.CANCELED,
    # A trigger order that fired: it now rests on the book (or fills) like a regular order.
    "triggered": OrderState.OPEN,
    "marginCanceled": OrderState.CANCELED,
    "vaultWithdrawalCanceled": OrderState.CANCELED,
    "openInterestCapCanceled": OrderState.CANCELED,
    "scheduledCancel": OrderState.CANCELED,
    "tickRejected": OrderState.FAILED,
    "iocCancelRejected": OrderState.FAILED,
    "badTriggerPxRejected": OrderState.FAILED,
    "marketOrderNoLiquidityRejected": OrderState.FAILED,
    "positionIncreaseAtOpenInterestCapRejected": OrderState.FAILED,
    "positionFlipAtOpenInterestCapRejected": OrderState.FAILED,
    "tooAggressiveAtOpenInterestCapRejected": OrderState.FAILED,
    "openInterestIncreaseRejected": OrderState.FAILED,
    "insufficientSpotBalanceRejected": OrderState.FAILED,
    "oracleRejected": OrderState.FAILED,
    "perpMaxPositionRejected": OrderState.FAILED,
    # Returned by the exchange, although not listed in the documented status table.
    "tooManyOpenOrdersRejected": OrderState.FAILED,
}

HEARTBEAT_TIME_INTERVAL = 30.0
# Max time to wait for a websocket message before assuming the connection is half-open (no data, no close
# frame) and forcing a keepalive ping / reconnection. Set above HEARTBEAT_TIME_INTERVAL so the periodic ping
# (and its pong) keeps a healthy connection from timing out.
WS_MESSAGE_TIMEOUT = 60.0

MAX_REQUEST = 1_200
ALL_ENDPOINTS_LIMIT = "All"

RATE_LIMITS = [
    RateLimit(ALL_ENDPOINTS_LIMIT, limit=MAX_REQUEST, time_interval=60),

    # Weight Limits for individual endpoints
    RateLimit(limit_id=SNAPSHOT_REST_URL, limit=MAX_REQUEST, time_interval=60,
              linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)]),
    RateLimit(limit_id=TICKER_PRICE_CHANGE_URL, limit=MAX_REQUEST, time_interval=60,
              linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)]),
    RateLimit(limit_id=EXCHANGE_INFO_URL, limit=MAX_REQUEST, time_interval=60,
              linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)]),
    RateLimit(limit_id=PING_URL, limit=MAX_REQUEST, time_interval=60,
              linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)]),
    RateLimit(limit_id=ORDER_URL, limit=MAX_REQUEST, time_interval=60,
              linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)]),
    RateLimit(limit_id=CREATE_ORDER_URL, limit=MAX_REQUEST, time_interval=60,
              linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)]),
    RateLimit(limit_id=CANCEL_ORDER_URL, limit=MAX_REQUEST, time_interval=60,
              linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)]),

    RateLimit(limit_id=ACCOUNT_TRADE_LIST_URL, limit=MAX_REQUEST, time_interval=60,
              linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)]),
    RateLimit(limit_id=SET_LEVERAGE_URL, limit=MAX_REQUEST, time_interval=60,
              linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)]),
    RateLimit(limit_id=ACCOUNT_INFO_URL, limit=MAX_REQUEST, time_interval=60,
              linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)]),
    RateLimit(limit_id=POSITION_INFORMATION_URL, limit=MAX_REQUEST, time_interval=60,
              linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)]),
    RateLimit(limit_id=GET_LAST_FUNDING_RATE_PATH_URL, limit=MAX_REQUEST, time_interval=60,
              linked_limits=[LinkedLimitWeightPair(ALL_ENDPOINTS_LIMIT)]),

]
ORDER_NOT_EXIST_MESSAGE = "order"
UNKNOWN_ORDER_MESSAGE = "Order was never placed, already canceled, or filled"
