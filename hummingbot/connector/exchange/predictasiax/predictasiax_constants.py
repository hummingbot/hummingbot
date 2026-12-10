from decimal import Decimal

from hummingbot.core.api_throttler.data_types import LinkedLimitWeightPair, RateLimit
from hummingbot.core.data_type.in_flight_order import OrderState

EXCHANGE_NAME = "predictasiax"
DEFAULT_DOMAIN = "predictasiax"

REST_URL = "https://api.predictasiax.com"
# Market data (order book, trades) is served by the exchange's own web origin.
MARKET_DATA_URL = "https://predictasiax.com"
WSS_URL = "wss://predictasiax.com/ws"

HBOT_ORDER_ID_PREFIX = "PAX"
# Sent as the Idempotency-Key header too, which accepts 8 to 128 characters of [A-Za-z0-9_-].
MAX_ORDER_ID_LEN = 40

# Every market is a binary YES/NO market settled in USDT. Each outcome is its own trading pair:
# market "btc-200000-hit-2026" gives BTC_200000_HIT_2026_YES-USDT and BTC_200000_HIT_2026_NO-USDT.
QUOTE_ASSET = "USDT"
OUTCOMES = ("YES", "NO")
SYMBOL_SEPARATOR = ":"

# Prices are probabilities. Orders that can rest (limit, post-only) must sit on the tick grid:
# 0.01 steps from 0.04 to 0.96, 0.001 steps below 0.04 and above 0.96.
MIN_PRICE = Decimal("0.001")
MAX_PRICE = Decimal("0.999")
FINE_TICK = Decimal("0.001")
COARSE_TICK = Decimal("0.01")
COARSE_TICK_LOW = Decimal("0.04")
COARSE_TICK_HIGH = Decimal("0.96")
# Orders that never rest (ioc, used for market orders) take 4 decimals.
TAKER_PRICE_QUANTUM = Decimal("0.0001")
SIZE_QUANTUM = Decimal("0.000001")
# Order notional (size x price) bounds: 1 to 100,000 USDT per order. A SELL of the whole sellable
# position is admitted below the minimum.
MIN_ORDER_NOTIONAL = Decimal("1")

# REST paths
HEALTH_PATH_URL = "/v1/health"
MARKETS_PATH_URL = "/v1/markets"
# Consolidated order book of one market, as the exchange holds it: YES bids include the
# offers implied by NO asks (1 - p), YES asks include those implied by NO bids. The NO book is
# its exact complement. Same snapshot as the WebSocket "book:<market>" channel, same seq.
MARKET_BOOK_PATH_URL = "/api/orderbook/{}?format=l2"
ORDERS_PATH_URL = "/v1/orders"
ORDER_PATH_URL = "/v1/orders/{}"
BALANCE_PATH_URL = "/v1/balance"
POSITIONS_PATH_URL = "/v1/positions"
FEES_ESTIMATE_PATH_URL = "/v1/fees/estimate"
WS_TOKEN_PATH_URL = "/v1/ws/token"
# Fills of the account's orders, newest first; ?order_id= narrows to one order. role maker|taker,
# price per share in the order's outcome, fee_usdt the fee charged.
FILLS_PATH_URL = "/v1/fills"
FILLS_PAGE_LIMIT = 200
# Fills of an order placed on the WebSocket are read from FILLS_PATH_URL; the trade store can
# trail the order reply by a moment.
FILLS_ATTEMPTS = 4
FILLS_RETRY_DELAY = 0.5
# A placement answered DUPLICATE without the order id is sent again (same client order id) this
# many times; the exchange answers a repeat with the order it placed for that client order id.
DUPLICATE_RESEND_ATTEMPTS = 2
DUPLICATE_RESEND_DELAY = 0.5
# Reads of GET /v1/orders?client_order_id= for an order still not named after the repeats.
DUPLICATE_LOOKUP_ATTEMPTS = 3

MARKETS_PAGE_LIMIT = 100
ORDERS_PAGE_LIMIT = 200

# Order states reported by /v1/orders
ORDER_STATE = {
    "OPEN": OrderState.OPEN,
    "PARTIAL": OrderState.PARTIALLY_FILLED,
    "PARTIALLY_FILLED": OrderState.PARTIALLY_FILLED,
    "FILLED": OrderState.FILLED,
    "CANCELLED": OrderState.CANCELED,
    "CANCELED": OrderState.CANCELED,
    "EXPIRED": OrderState.CANCELED,
    "REJECTED": OrderState.FAILED,
}
OPEN_ORDER_STATUSES = "open,partially_filled"

# Taker fee curve, published by /v1/fees/estimate ("paf"): clamp(base x 4p(1-p), floor, ceiling)
# basis points of the fill notional at fill price p; a fill between two buyers of opposite
# outcomes (reported in "mint_fills") pays half. Account discounts (VIP / PAX holding) come off it, so it is an upper bound. Resting
# (maker) orders pay no fee. The values below are used until the published ones are read.
PAF_BASE_BPS = Decimal("20")
PAF_FLOOR_BPS = Decimal("8")
PAF_CEILING_BPS = Decimal("25")
TAKER_FEE_CEILING = PAF_CEILING_BPS / Decimal("10000")

# WebSocket
WS_PING_INTERVAL = 25.0
WS_AUTH_TIMEOUT = 10.0
# Order book channel per market: "book:<market id>". The server answers a subscription with a
# book_snapshot {seq, epoch, bids, asks}, then sends book_delta {seq, changes: [[bid|ask, price,
# absolute size]]} with seq rising by exactly one per change, and last_trade {price, size, side}
# for every fill (YES terms; side is the taker's direction). A gap in seq means a lost delta:
# BOOK_SNAPSHOT asks for a fresh snapshot. epoch changes when the server restarts.
WS_BOOK_TOPIC = "book:{}"
WS_BOOK_SNAPSHOT_EVENT = "book_snapshot"
WS_BOOK_DELTA_EVENT = "book_delta"
WS_LAST_TRADE_EVENT = "last_trade"
WS_BOOK_ERROR_EVENT = "book_error"
WS_BOOK_RESYNC_METHOD = "BOOK_SNAPSHOT"
# update_id = epoch (ms) x this + seq, so ids keep rising across server restarts.
BOOK_EPOCH_SCALE = 1_000_000
# Deltas held per market while its snapshot is awaited; more than this requests a fresh snapshot.
BOOK_PENDING_DELTAS_MAX = 1_000
# Every socket starts subscribed to these busy price streams; the connector does not use them.
WS_DEFAULT_CHANNELS = ["ticker", "fast_tick"]
# Account events delivered to a socket signed in with an API sign-in token. Their payloads are
# not part of the public contract, so they only trigger a REST refresh of orders and balances.
WS_ACCOUNT_EVENTS = {
    "user_orders_update", "order_filled", "order_update", "balance_updated", "position_updated", "trade_result",
}

# Order entry on the signed-in WebSocket (docs.predictasiax.com/rate-limits#ws-orders), for API keys
# of builder accounts at every tier that places real orders. Each request carries a req_id and gets
# one reply with it (order_ack / cancel_ack). It does not use the REST orders:create budget: placing
# and cancelling have per-second token buckets sized by the account's 30-day volume, reported on
# sign-in in "authenticated".order_entry (orders_per_s, cancels_per_s, in_flight); the values below
# are the lowest tier's, used until the reported ones are read.
WS_PLACE_ORDER_LIMIT_ID = "WSPlaceOrder"
WS_CANCEL_ORDER_LIMIT_ID = "WSCancelOrder"
WS_ORDERS_PER_S = 10
WS_CANCELS_PER_S = 20
WS_ORDER_IN_FLIGHT = 64
WS_ORDER_REPLY_TIMEOUT = 10.0
WS_ORDER_ATTEMPTS = 3
WS_ORDER_RETRY_DELAY = 0.5
# The key cannot place orders on the socket: REST is used, and the socket is tried again later.
WS_ORDER_ENTRY_OFF_CODES = {"ORDER_ENTRY_NOT_AVAILABLE", "TIER_NOT_ELIGIBLE", "SCOPE_MISSING"}
WS_ORDER_ENTRY_RETRY_AFTER = 600.0
WS_ORDER_CONNECT_RETRY_AFTER = 30.0
# Refused before it was submitted, and not counted: sign in again, then resend.
WS_ORDER_SIGN_IN_CODES = {"SESSION_EXPIRED", "AUTH_REQUIRED"}
# Refused before it was submitted, and not counted: this request goes over REST instead.
WS_ORDER_REST_CODES = {"RATE_LIMITED", "TOO_MANY_IN_FLIGHT"}

# Rate limits: fixed 60-second windows per API key and scope (docs.predictasiax.com/rate-limits).
ONE_MINUTE = 60
SCOPE_MARKETS_READ = "markets:read"
SCOPE_ORDERS_READ = "orders:read"
SCOPE_ORDERS_CREATE = "orders:create"
SCOPE_ORDERS_CANCEL = "orders:cancel"
SCOPE_PORTFOLIO_READ = "portfolio:read"
ORDER_CANCEL_LIMIT_ID = "OrderCancel"
MARKET_BOOK_LIMIT_ID = "MarketBook"

RATE_LIMITS = [
    RateLimit(limit_id=SCOPE_MARKETS_READ, limit=600, time_interval=ONE_MINUTE),
    RateLimit(limit_id=SCOPE_ORDERS_READ, limit=300, time_interval=ONE_MINUTE),
    RateLimit(limit_id=SCOPE_ORDERS_CREATE, limit=30, time_interval=ONE_MINUTE),
    RateLimit(limit_id=SCOPE_ORDERS_CANCEL, limit=60, time_interval=ONE_MINUTE),
    RateLimit(limit_id=SCOPE_PORTFOLIO_READ, limit=120, time_interval=ONE_MINUTE),
    RateLimit(limit_id=HEALTH_PATH_URL, limit=60, time_interval=ONE_MINUTE),
    RateLimit(limit_id=WS_TOKEN_PATH_URL, limit=10, time_interval=ONE_MINUTE),
    RateLimit(limit_id=MARKETS_PATH_URL, limit=600, time_interval=ONE_MINUTE,
              linked_limits=[LinkedLimitWeightPair(SCOPE_MARKETS_READ)]),
    RateLimit(limit_id=MARKET_BOOK_LIMIT_ID, limit=120, time_interval=ONE_MINUTE),
    RateLimit(limit_id=FEES_ESTIMATE_PATH_URL, limit=600, time_interval=ONE_MINUTE,
              linked_limits=[LinkedLimitWeightPair(SCOPE_MARKETS_READ)]),
    RateLimit(limit_id=ORDERS_PATH_URL, limit=300, time_interval=ONE_MINUTE,
              linked_limits=[LinkedLimitWeightPair(SCOPE_ORDERS_READ)]),
    RateLimit(limit_id="OrderCreate", limit=30, time_interval=ONE_MINUTE,
              linked_limits=[LinkedLimitWeightPair(SCOPE_ORDERS_CREATE)]),
    RateLimit(limit_id=ORDER_CANCEL_LIMIT_ID, limit=60, time_interval=ONE_MINUTE,
              linked_limits=[LinkedLimitWeightPair(SCOPE_ORDERS_CANCEL)]),
    RateLimit(limit_id=FILLS_PATH_URL, limit=300, time_interval=ONE_MINUTE,
              linked_limits=[LinkedLimitWeightPair(SCOPE_ORDERS_READ)]),
    RateLimit(limit_id=WS_PLACE_ORDER_LIMIT_ID, limit=WS_ORDERS_PER_S, time_interval=1),
    RateLimit(limit_id=WS_CANCEL_ORDER_LIMIT_ID, limit=WS_CANCELS_PER_S, time_interval=1),
    RateLimit(limit_id=BALANCE_PATH_URL, limit=120, time_interval=ONE_MINUTE,
              linked_limits=[LinkedLimitWeightPair(SCOPE_PORTFOLIO_READ)]),
    RateLimit(limit_id=POSITIONS_PATH_URL, limit=120, time_interval=ONE_MINUTE,
              linked_limits=[LinkedLimitWeightPair(SCOPE_PORTFOLIO_READ)]),
]
ORDER_CREATE_LIMIT_ID = "OrderCreate"
