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

MARKETS_PAGE_LIMIT = 100
ORDERS_PAGE_LIMIT = 200
MAX_PAGES = 50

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
# Every socket starts subscribed to these busy price streams; the connector does not use them.
WS_DEFAULT_CHANNELS = ["ticker", "fast_tick"]
# Account events delivered to a socket signed in with an API sign-in token. Their payloads are
# not part of the public contract, so they only trigger a REST refresh of orders and balances.
WS_ACCOUNT_EVENTS = {
    "user_orders_update", "order_filled", "order_update", "balance_updated", "position_updated", "trade_result",
}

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
    RateLimit(limit_id=BALANCE_PATH_URL, limit=120, time_interval=ONE_MINUTE,
              linked_limits=[LinkedLimitWeightPair(SCOPE_PORTFOLIO_READ)]),
    RateLimit(limit_id=POSITIONS_PATH_URL, limit=120, time_interval=ONE_MINUTE,
              linked_limits=[LinkedLimitWeightPair(SCOPE_PORTFOLIO_READ)]),
]
ORDER_CREATE_LIMIT_ID = "OrderCreate"
