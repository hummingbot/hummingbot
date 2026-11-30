"""Jupiter: the Swap API (https://developers.jup.ag/docs/swap).

**Exact in** (a SELL): ``GET /swap/v2/build`` quotes and builds in one call. It
answers the route's amounts and its instructions (compute budget, setup, swap,
cleanup) for the taker, with the lookup tables they compile against. That
endpoint ignores an exact-out mode.

**Exact out** (a BUY, a set amount received): ``GET /swap/v1/quote`` with
``swapMode=ExactOut``, then ``POST /swap/v1/swap-instructions`` for that
quote's instructions. Jupiter routes exact out through fewer venues than exact
in, so a pair can have no exact-out route (:class:`common.NoRoute`).

No platform fee is asked for. The connector's API key is sent as ``x-api-key``
when one is set; without it the calls run on Jupiter's keyless tier, which is
rate limited.
A call refused for the rate limit (HTTP 429) is asked once more, after its
``Retry-After``.
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping

from hummingbot.connector.gateway.solana.adapter import Built, Context, Quote
from hummingbot.connector.gateway.solana.connectors import router_base as common
from hummingbot.connector.gateway.solana.connectors.jupiter import jupiter_constants as CONSTANTS, jupiter_web_utils
from hummingbot.connector.gateway.solana.intents import ExecuteRouterSwap, Intent, in_bps

NAME = CONSTANTS.NAME
PROGRAM = CONSTANTS.PROGRAM
DISCRIMINATORS = CONSTANTS.DISCRIMINATORS


class Jupiter(common.Router):
    name: ClassVar[str] = NAME
    program_ids: ClassVar[Mapping[str, str]] = {PROGRAM: CONSTANTS.PROGRAM_NAME}
    discriminators: ClassVar[Mapping[str, Mapping[bytes, str]]] = {
        PROGRAM: DISCRIMINATORS
    }
    budgets = tuple({"maxAccounts": str(n)} for n in CONSTANTS.MAX_ACCOUNTS)

    async def quote_within(
        self, intent: ExecuteRouterSwap, ctx: Context, budget: Mapping[str, Any]
    ) -> Quote:
        input_mint, output_mint = await common.swap_mints(intent, ctx)
        if not intent.exactIn:
            return await self._quote_exact_out(intent, output_mint, budget)
        requested = common.raw_amount(intent, input_mint)
        params = {
            "inputMint": intent.tokenIn,
            "outputMint": intent.tokenOut,
            "amount": str(requested),
            "taker": intent.owner,
            "slippageBps": str(in_bps(intent.slippagePct)),
            **budget,
        }
        answer = await jupiter_web_utils.request("GET", CONSTANTS.BUILD_URL, params=params)
        return read_build(answer, intent, requested)

    async def _quote_exact_out(
        self, intent: ExecuteRouterSwap, output_mint: Any, budget: Mapping[str, Any]
    ) -> Quote:
        """A BUY: the route that receives exactly ``intent.amount`` of the
        output, quoted and then built."""
        requested = common.raw_amount(intent, output_mint)
        try:
            quoted = await jupiter_web_utils.request(
                "GET",
                CONSTANTS.QUOTE_URL,
                params={
                    "inputMint": intent.tokenIn,
                    "outputMint": intent.tokenOut,
                    "amount": str(requested),
                    "swapMode": "ExactOut",
                    "slippageBps": str(in_bps(intent.slippagePct)),
                    **budget,
                },
            )
        except common.RateLimited:
            raise
        except common.RouterError as e:
            if any(code in str(e) for code in CONSTANTS.NO_ROUTE_CODES):
                raise common.NoRoute(
                    NAME,
                    f"has no exact-out route to receive {intent.amount} of {intent.tokenOut} "
                    f"for {intent.tokenIn}",
                ) from None
            raise
        if not isinstance(quoted, dict) or quoted.get("swapMode") != "ExactOut":
            raise common.RouterError(NAME, "did not answer an ExactOut quote")
        out_amount = common.amount(NAME, quoted.get("outAmount"), "outAmount")
        if out_amount != requested:
            raise common.RouterError(
                NAME, f"quoted {out_amount} out for an exact-out swap of {requested}"
            )
        built = await jupiter_web_utils.request(
            "POST",
            CONSTANTS.INSTRUCTIONS_URL,
            body={
                "quoteResponse": quoted,
                "userPublicKey": intent.owner,
                "wrapAndUnwrapSol": True,
            },
        )
        return read_exact_out(quoted, built, intent, requested)

    def endpoint(self) -> str:
        return f"{CONSTANTS.API}, {jupiter_web_utils.tier()}"

    async def build(self, intent: Intent, quote: Quote, ctx: Context) -> Built:
        return common.carried_build(
            NAME, quote, {PROGRAM: DISCRIMINATORS}, self.swap(intent)
        )


def _route(plan: Any) -> list[dict[str, Any]]:
    return [
        {
            "venue": leg["swapInfo"]["label"],
            "poolAddress": leg["swapInfo"]["ammKey"],
            "inputMint": leg["swapInfo"]["inputMint"],
            "outputMint": leg["swapInfo"]["outputMint"],
            "inAmount": leg["swapInfo"]["inAmount"],
            "outAmount": leg["swapInfo"]["outAmount"],
            "percent": leg["percent"],
        }
        for leg in plan or []
    ]


def read_exact_out(
    quoted: Mapping[str, Any], built: Any, intent: ExecuteRouterSwap, requested: int
) -> Quote:
    """A ``/swap/v1/quote`` ExactOut answer and its ``/swap/v1/swap-instructions``
    as a quote that carries its build. ``in_amount`` is what the route expects
    to spend; ``details["max_in"]`` the most it may (the slippage bound)."""
    if not isinstance(built, dict):
        raise common.RouterError(NAME, f"answered {type(built).__name__}, not instructions")
    if "error" in built:
        raise common.RouterError(NAME, str(built["error"]))
    if built.get("tokenLedgerInstruction"):
        raise common.RouterError(NAME, "answered a token-ledger instruction, which a swap does not need")
    try:
        raws = [
            *built["computeBudgetInstructions"],
            *built["setupInstructions"],
            built["swapInstruction"],
            *([built["cleanupInstruction"]] if built.get("cleanupInstruction") else []),
            *built.get("otherInstructions", []),
        ]
        tables = list(built["addressLookupTableAddresses"] or [])
    except (KeyError, TypeError) as e:
        raise common.RouterError(NAME, f"answered instructions without {e}") from None
    in_amount = common.amount(NAME, quoted.get("inAmount"), "inAmount")
    max_in = common.amount(NAME, quoted.get("otherAmountThreshold"), "otherAmountThreshold")
    if max_in < in_amount:
        raise common.RouterError(
            NAME, f"answered a most-spent of {max_in}, less than the {in_amount} it expects to spend"
        )
    common.operation(NAME, raws, {PROGRAM: DISCRIMINATORS}, intent, max_in)
    return Quote(
        adapter=NAME,
        details={
            "instructions": raws,
            "lookup_tables": common.lookup_tables(NAME, tables),
            "route": _route(quoted.get("routePlan")),
            "price_impact_pct": common.impact_pct(NAME, quoted.get("priceImpactPct")),
            "max_in": max_in,
        },
        in_amount=in_amount,
        out_amount=requested,
        min_out=requested,
    )


def read_build(answer: Any, intent: ExecuteRouterSwap, requested: int) -> Quote:
    """A ``/swap/v2/build`` answer as a quote that carries its build."""
    if not isinstance(answer, dict):
        raise common.RouterError(NAME, f"answered {type(answer).__name__}, not a build")
    if "error" in answer:
        raise common.RouterError(NAME, str(answer["error"]))
    if answer.get("swapMode") != "ExactIn":
        raise common.RouterError(
            NAME, f"built a {answer.get('swapMode')!r} swap, not ExactIn"
        )
    try:
        raws = [
            *answer["computeBudgetInstructions"],
            *answer["setupInstructions"],
            answer["swapInstruction"],
            *(
                [answer["cleanupInstruction"]]
                if answer.get("cleanupInstruction")
                else []
            ),
            *answer.get("otherInstructions", []),
        ]
        tables = list(answer["addressesByLookupTableAddress"] or {})
    except (KeyError, TypeError) as e:
        raise common.RouterError(NAME, f"answered a build without {e}") from None
    in_amount = common.requested_in(NAME, answer.get("inAmount"), "inAmount", requested)
    common.operation(NAME, raws, {PROGRAM: DISCRIMINATORS}, intent, in_amount)
    return Quote(
        adapter=NAME,
        details={
            "instructions": raws,
            "lookup_tables": common.lookup_tables(NAME, tables),
            "route": _route(answer.get("routePlan")),
            "price_impact_pct": common.impact_pct(NAME, answer.get("priceImpactPct")),
        },
        in_amount=in_amount,
        out_amount=common.amount(NAME, answer.get("outAmount"), "outAmount"),
        min_out=common.amount(
            NAME, answer.get("otherAmountThreshold"), "otherAmountThreshold"
        ),
    )
