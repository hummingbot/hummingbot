"""Jupiter's endpoints, program and instructions."""

from hummingbot.connector.gateway.solana import program_errors

NAME = "jupiter"
API = "https://api.jup.ag"
#: Exact in: quotes and builds in one call.
BUILD_URL = f"{API}/swap/v2/build"
#: Exact out: a quote, then its instructions.
QUOTE_URL = f"{API}/swap/v1/quote"
INSTRUCTIONS_URL = f"{API}/swap/v1/swap-instructions"
#: Tokens by symbol, name or mint (up to :data:`TOKENS_PER_SEARCH` mints, comma separated).
TOKEN_SEARCH_URL = f"{API}/tokens/v2/search"
#: Every token carrying a tag.
TOKEN_TAG_URL = f"{API}/tokens/v2/tag"
VERIFIED_TAG = "verified"
TOKENS_PER_SEARCH = 100

#: After an HTTP 429 without a ``Retry-After``, the call is asked once more after this.
RATE_LIMIT_WAIT_S = 2.1

PROGRAM = program_errors.JUPITER
PROGRAM_NAME = "Jupiter Aggregator v6"
#: How many accounts Jupiter may route through (its default is 64), loosest
#: first: a route that comes out over 1,232 bytes is quoted again within the
#: next tighter one.
MAX_ACCOUNTS = (40, 32, 24)

#: Jupiter's answers that mean it has no route for the swap as asked.
NO_ROUTE_CODES = ("COULD_NOT_FIND_ANY_ROUTE", "NO_ROUTES_FOUND", "ROUTE_PLAN_DOES_NOT_CONSUME_ALL_THE_AMOUNT")

#: The Jupiter v6 instructions a route is built of (from its IDL): exact in, then exact out.
DISCRIMINATORS: dict[bytes, str] = {
    bytes.fromhex("e517cb977ae3ad2a"): "route",
    bytes.fromhex("c1209b3341d69c81"): "shared_accounts_route",
    bytes.fromhex("bb64facc31c4af14"): "route_v2",
    bytes.fromhex("d19853937cfed8e9"): "shared_accounts_route_v2",
    bytes.fromhex("d033ef977b2bed5c"): "exact_out_route",
    bytes.fromhex("b0d169a89a7d453e"): "shared_accounts_exact_out_route",
    bytes.fromhex("9d8ab85215f4f324"): "exact_out_route_v2",
    bytes.fromhex("3560e5cad8bbfa18"): "shared_accounts_exact_out_route_v2",
    bytes.fromhex("93f17b64f484ae76"): "create_token_account",
    bytes.fromhex("cb816785c57d6b56"): "close_wsol_token_account",
}
