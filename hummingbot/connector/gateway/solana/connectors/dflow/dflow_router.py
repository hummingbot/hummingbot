"""DFlow: ``GET /quote`` then ``POST /swap-instructions``
(https://pond.dflow.net/resources/trading-api/imperative/swap-instructions).

The quote is wallet-free; the build turns exactly that quote into the owner's
instructions. No platform fee is asked for.

DFlow quotes exact in only. A SELL is quoted as asked. A BUY (a set amount
received) is approximated, as Gateway does it: the amount is first quoted as a
sale, and what that sale would pay is then quoted as the swap's input. The
swap spends exactly that input and receives about the amount asked, no less
than its slippage allows (``details["approximate"]``).
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping

from hummingbot.connector.gateway.solana.adapter import Built, Context, Quote, Step
from hummingbot.connector.gateway.solana.connectors import router_base as common
from hummingbot.connector.gateway.solana.connectors.dflow import dflow_constants as CONSTANTS, dflow_web_utils
from hummingbot.connector.gateway.solana.intents import ExecuteRouterSwap, Intent, in_bps

NAME = CONSTANTS.NAME
PROGRAM = CONSTANTS.PROGRAM
DISCRIMINATORS = CONSTANTS.DISCRIMINATORS


class DFlow(common.Router):
    name: ClassVar[str] = NAME
    program_ids: ClassVar[Mapping[str, str]] = {PROGRAM: CONSTANTS.PROGRAM_NAME}
    discriminators: ClassVar[Mapping[str, Mapping[bytes, str]]] = {PROGRAM: DISCRIMINATORS}
    budgets = CONSTANTS.BUDGETS

    async def _exact_in(
        self, input_mint: str, output_mint: str, amount: int, slippage_bps: int, budget: Mapping[str, Any]
    ) -> Any:
        return await dflow_web_utils.request(
            "GET",
            "/quote",
            params={
                "inputMint": input_mint,
                "outputMint": output_mint,
                "amount": str(amount),
                "slippageBps": str(slippage_bps),
                **budget,
            },
        )

    async def quote_within(
        self, intent: ExecuteRouterSwap, ctx: Context, budget: Mapping[str, Any]
    ) -> Quote:
        input_mint, output_mint = await common.swap_mints(intent, ctx)
        slippage_bps = in_bps(intent.slippagePct)
        if intent.exactIn:
            requested = common.raw_amount(intent, input_mint)
            answer = await self._exact_in(intent.tokenIn, intent.tokenOut, requested, slippage_bps, budget)
            return read_quote(answer, requested, approximate=False)
        wanted = common.raw_amount(intent, output_mint)
        sale = await self._exact_in(intent.tokenOut, intent.tokenIn, wanted, slippage_bps, budget)
        if not isinstance(sale, dict):
            raise common.RouterError(NAME, f"answered {type(sale).__name__}, not a quote")
        spend = common.amount(NAME, sale.get("outAmount"), "outAmount")
        if spend <= 0:
            raise common.NoRoute(
                NAME, f"quotes nothing for selling {intent.amount} of {intent.tokenOut}, so the buy cannot be sized"
            )
        answer = await self._exact_in(intent.tokenIn, intent.tokenOut, spend, slippage_bps, budget)
        return read_quote(answer, spend, approximate=True)

    def endpoint(self) -> str:
        return dflow_web_utils.tier()

    async def build(self, intent: Intent, quote: Quote, ctx: Context) -> Built:
        intent = self.swap(intent)
        if quote.adapter != NAME:
            raise common.RouterError(NAME, f"cannot build a quote from {quote.adapter}")
        answer = await dflow_web_utils.request(
            "POST",
            "/swap-instructions",
            body={
                "userPublicKey": intent.owner,
                "quoteResponse": quote.details["response"],
                "wrapAndUnwrapSol": True,
                "dynamicComputeUnitLimit": False,
            },
        )
        return read_instructions(answer, intent, quote.in_amount)


def read_quote(answer: Any, requested: int, approximate: bool) -> Quote:
    """A ``/quote`` answer as a quote the build turns into instructions.
    ``requested`` is the input it was asked for, raw."""
    if not isinstance(answer, dict):
        raise common.RouterError(NAME, f"answered {type(answer).__name__}, not a quote")
    if answer.get("platformFee"):
        raise common.RouterError(NAME, f"quoted a platform fee that was not asked for: {answer['platformFee']!r}")
    return Quote(
        adapter=NAME,
        details={
            "response": answer,
            "approximate": approximate,
            "route": [
                {
                    "venue": leg["venue"],
                    "poolAddress": leg["marketKey"],
                    "inputMint": leg["inputMint"],
                    "outputMint": leg["outputMint"],
                    "inAmount": leg["inAmount"],
                    "outAmount": leg["outAmount"],
                }
                for leg in answer.get("routePlan", [])
            ],
            "price_impact_pct": common.impact_pct(NAME, answer.get("priceImpactPct")),
        },
        in_amount=common.requested_in(NAME, answer.get("inAmount"), "inAmount", requested),
        out_amount=common.amount(NAME, answer.get("outAmount"), "outAmount"),
        min_out=common.amount(NAME, answer.get("otherAmountThreshold"), "otherAmountThreshold"),
    )


def read_instructions(answer: Any, intent: ExecuteRouterSwap, in_amount: int) -> Built:
    """A ``/swap-instructions`` answer as the build."""
    if not isinstance(answer, dict):
        raise common.RouterError(NAME, f"answered {type(answer).__name__}, not instructions")
    try:
        raws = [
            *answer["computeBudgetInstructions"],
            *answer["setupInstructions"],
            answer["swapInstruction"],
            *answer.get("cleanupInstructions", []),
            *answer.get("otherInstructions", []),
        ]
        tables = answer["addressLookupTableAddresses"]
    except (KeyError, TypeError) as e:
        raise common.RouterError(NAME, f"answered instructions without {e}") from None
    return Built(
        steps=[
            Step(
                instructions=common.operation(NAME, raws, {PROGRAM: DISCRIMINATORS}, intent, in_amount),
                lookup_tables=common.lookup_tables(NAME, tables),
            )
        ]
    )
