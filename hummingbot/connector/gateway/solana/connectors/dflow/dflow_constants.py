"""DFlow's endpoints, program and instructions."""

from hummingbot.connector.gateway.solana import program_errors

NAME = "dflow"
#: With an API key set, the production API (``x-api-key``); without one, the
#: keyless and rate-limited dev endpoint.
PRODUCTION = "https://quote-api.dflow.net"
DEV = "https://dev-quote-api.dflow.net"
#: After an HTTP 429 without a ``Retry-After``, the call is asked once more after this.
RATE_LIMIT_WAIT_S = 1.1

PROGRAM = program_errors.DFLOW
PROGRAM_NAME = "DFlow Swap Orchestrator"
#: DFlow's own route, then at most two legs, then a direct route.
BUDGETS = ({}, {"maxRouteLength": "2"}, {"onlyDirectRoutes": "true"})

#: The swap orchestrator's instructions an exact-in swap is built of (from its IDL).
DISCRIMINATORS: dict[bytes, str] = {
    bytes.fromhex("f8c69e91e17587c8"): "swap",
    bytes.fromhex("414b3f4ceb5b5b88"): "swap2",
    bytes.fromhex("a8ac184dc59c8765"): "swap_with_destination",
    bytes.fromhex("cd4d7f6cf120c4c3"): "swap_with_destination_native",
    bytes.fromhex("5f7bd5f67a0156e7"): "swap2_with_destination",
    bytes.fromhex("de64b892bac469a5"): "swap2_with_destination_native",
    bytes.fromhex("2f3e9bac83cd25c9"): "wrap_sol",
    bytes.fromhex("63280e692d6bacc9"): "unwrap_sol",
    bytes.fromhex("e84b8c88fa4ee0bc"): "close_empty_token_account",
}
