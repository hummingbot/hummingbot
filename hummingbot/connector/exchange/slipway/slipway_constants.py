from decimal import Decimal

from hummingbot.core.api_throttler.data_types import LinkedLimitWeightPair, RateLimit
from hummingbot.core.data_type.in_flight_order import OrderState

EXCHANGE_NAME = "slipway"
DEFAULT_DOMAIN = "slipway"

# Slipway's bot API. Mainnet needs no access code. The same API also serves the practice exchange (fake money),
# which asks for an access code (sent as "Authorization: Bearer <code>"); set slipway_api_url to use it.
REST_URL = "https://api.slipway.exchange"

HBOT_ORDER_ID_PREFIX = "SLIPHB"
MAX_ORDER_ID_LEN = 32

QUOTE = "USDC"
QUOTE_DENOM = "uusdc"
UNIT = Decimal(1_000_000)          # 1 token = 1,000,000 base units
TICK = Decimal("0.000001")         # prices and amounts have 6 decimals
MIN_ORDER_VALUE = Decimal("1")     # the chain refuses orders worth less than $1
MAX_TAKER_FEE = Decimal("0.0004")  # held on top of a buy for its fee
BLOCK_SECONDS = 2.0                # one batch auction per market per block
MARKET_SLIPPAGE = Decimal("0.05")  # MARKET orders: immediate, worst price last +/- 5%
MAX_MSGS_PER_TX = 25
OUTBOX_DELAY = 0.05                # places and cancels queued within this window share one transaction
# The most network fee the connector will sign for one transaction, whatever /v1/info says. The largest normal
# transaction (25 messages) costs about 0.0075 USDC. Set slipway_max_network_fee to change it.
MAX_NETWORK_FEE = Decimal("0.02")
FEE_DENOM = "uusdc"                # the only coin the connector pays network fees in
FILL_KEEP_SECONDS = 120.0          # fills of an order no longer tracked are kept this long, then dropped

# Bot API paths
INFO_PATH = "/v1/info"
MARKETS_PATH = "/v1/markets"
BOOK_PATH = "/v1/book"
TRADES_PATH = "/v1/trades"
ORDERS_PATH = "/v1/orders"
BALANCES_PATH = "/v1/balances"
ACCOUNT_PATH = "/v1/account"
FEES_PATH = "/v1/fees"
BROADCAST_PATH = "/v1/broadcast"
STREAM_PATH = "/v1/stream"
FILLS_PATH = "/v1/fills"           # an account's fill history
ORDER_PATH = "/v1/order"           # what happened to one order, open or not

# Transaction message type URLs
MSG_PLACE_ORDER = "/slipway.exchange.v1.MsgPlaceOrder"
MSG_CANCEL_ORDER = "/slipway.exchange.v1.MsgCancelOrder"
PUBKEY_TYPE = "/cosmos.crypto.secp256k1.PubKey"
ADDRESS_PREFIX = "slip"

ORDER_STATE = {
    "open": OrderState.OPEN,
    "canceled": OrderState.CANCELED,
    "filled": OrderState.FILLED,
}

GLOBAL_LIMIT_ID = "slipway_all"
_PER_SECOND = 15
RATE_LIMITS = [RateLimit(limit_id=GLOBAL_LIMIT_ID, limit=_PER_SECOND, time_interval=1)] + [
    RateLimit(limit_id=p, limit=_PER_SECOND, time_interval=1, linked_limits=[LinkedLimitWeightPair(GLOBAL_LIMIT_ID)])
    for p in (INFO_PATH, MARKETS_PATH, BOOK_PATH, TRADES_PATH, ORDERS_PATH, BALANCES_PATH, ACCOUNT_PATH, FEES_PATH,
              BROADCAST_PATH, FILLS_PATH, ORDER_PATH)
]
