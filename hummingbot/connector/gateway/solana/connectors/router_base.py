"""What the router adapters share: their HTTP calls, reading a router's
instructions into solders, and the checks every route passes before it is
handed to the pipeline.

A router answers instructions for the owner's wallet. The pipeline compiles
the transaction and sets its own compute budget, so a router's compute-unit
limit and price are dropped here; every other instruction is kept, and must be
one the adapter declares or one of the few core instructions a swap needs
(:func:`_check_core`), all of them on the owner's own accounts:

- creating the owner's associated token account (Associated Token Account
  ``Create`` or ``CreateIdempotent``, paid by the owner or the fee payer);
- wrapping SOL: a System transfer from the owner into its own wSOL account,
  no more in all than the swap's input, and ``SyncNative`` on that account;
- closing the owner's wSOL account back to the owner;
- a heap frame or a loaded-accounts limit (Compute Budget).

Anything else of the System, Token, Token-2022, Associated Token Account or
Memo programs (an ``Approve``, a ``SetAuthority``, a transfer, a close to
another wallet, a memo) is refused.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import email.utils
import json
import time
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar, Mapping, Optional

import aiohttp
import condor_tx_py as native
from solders.instruction import AccountMeta, Instruction
from solders.pubkey import Pubkey

from hummingbot.connector.gateway.solana import accounts
from hummingbot.connector.gateway.solana.adapter import Built, Context, Quote, Step
from hummingbot.connector.gateway.solana.intents import ExecuteRouterSwap, Intent, IntentError, raw_units

COMPUTE_BUDGET = "ComputeBudget111111111111111111111111111111"
ASSOCIATED_TOKEN_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
#: Compute Budget's SetComputeUnitLimit and SetComputeUnitPrice: the pipeline
#: sets both, so a router's own are dropped.
_BUDGET_SET_BY_PIPELINE = (2, 3)
#: Compute Budget's RequestHeapFrame and SetLoadedAccountsDataSizeLimit: kept.
_BUDGET_KEPT = (1, 4)
#: Associated Token Account's Create (empty data, or 0) and CreateIdempotent.
_ATA_CREATES = (b"", b"\x00", b"\x01")
#: Token's CloseAccount and SyncNative.
_TOKEN_CLOSE, _TOKEN_SYNC_NATIVE = 9, 17
#: System's Transfer.
_SYSTEM_TRANSFER = 2

#: How long one router call may take.
TIMEOUT_S = 10.0
#: The longest a router's ``Retry-After`` is waited for before asking once
#: more; a longer one is refused at once, the quote's own deadline being near.
MAX_RETRY_WAIT_S = 3.0


class RouterError(RuntimeError):
    """A router that refused, failed or answered something unusable."""

    def __init__(self, router: str, message: str):
        super().__init__(f"{router}: {message}")
        self.router = router


class NoRoute(RouterError):
    """A router that has no route for the swap as asked."""


class RateLimited(RouterError):
    """A router that refused the call for its rate limit; ``retry_after_s``
    is how long it asked to be left alone, when it said."""

    def __init__(self, router: str, message: str, retry_after_s: Optional[float]):
        super().__init__(router, message)
        self.retry_after_s = retry_after_s


#: Each connector's API key, by its name, as the client's settings give it.
_API_KEYS: dict[str, str] = {}


def set_api_key(connector: str, key: Optional[str]) -> None:
    """``connector``'s API key; a blank one is none."""
    key = (key or "").strip()
    if key:
        _API_KEYS[connector] = key
    else:
        _API_KEYS.pop(connector, None)


def api_key(connector: str) -> Optional[str]:
    return _API_KEYS.get(connector)


async def swap_mints(
    intent: ExecuteRouterSwap, ctx: Context
) -> tuple[accounts.Mint, accounts.Mint]:
    """The swap's input and output mints, read."""
    mints = await accounts.mints(ctx.rpc, [intent.tokenIn, intent.tokenOut])
    return mints[intent.tokenIn], mints[intent.tokenOut]


def raw_amount(intent: ExecuteRouterSwap, mint: accounts.Mint) -> int:
    """The intent's amount in raw units of ``mint``; refused when it rounds to 0."""
    amount = raw_units(intent.amount, mint.decimals, "amount")
    if amount <= 0:
        raise IntentError(
            f"{intent.amount} of {mint.address} is less than one raw unit ({mint.decimals} decimals)"
        )
    return amount


async def request_json(
    router: str,
    method: str,
    url: str,
    *,
    params: Optional[Mapping[str, str]] = None,
    body: Optional[Any] = None,
    headers: Optional[Mapping[str, str]] = None,
    rate_limit_wait: Optional[float] = None,
) -> Any:
    """The JSON a router answers. A non-2xx status, a non-JSON body or no
    answer within :data:`TIMEOUT_S` raise :class:`RouterError` naming the
    status and the router's own message; request headers (its key) are never
    in an error. ``rate_limit_wait``: after an HTTP 429 the router is asked
    once more, after its ``Retry-After`` when it sends one (up to
    :data:`MAX_RETRY_WAIT_S`), else after that many seconds."""
    status, text, retry_after = await _request(
        router, method, url, params, body, headers
    )
    if status == 429 and rate_limit_wait is not None:
        wait = rate_limit_wait if retry_after is None else retry_after
        if wait <= MAX_RETRY_WAIT_S:
            await asyncio.sleep(wait)
            status, text, retry_after = await _request(
                router, method, url, params, body, headers
            )
    if status == 429:
        raise RateLimited(
            router,
            "rate limited (HTTP 429)"
            + (f"; asked to wait {retry_after:g}s" if retry_after is not None else ""),
            retry_after,
        )
    if not 200 <= status < 300:
        raise RouterError(router, f"HTTP {status}: {text.strip()[:300] or 'no body'}")
    try:
        return json.loads(text)
    except ValueError:
        raise RouterError(
            router, f"answered non-JSON: {text.strip()[:200]!r}"
        ) from None


def retry_after_s(value: Optional[str]) -> Optional[float]:
    """A ``Retry-After`` header in seconds: delay-seconds or an HTTP date;
    ``None`` when absent or unreadable."""
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, when.timestamp() - time.time())


async def _request(
    router: str,
    method: str,
    url: str,
    params: Optional[Mapping[str, str]],
    body: Optional[Any],
    headers: Optional[Mapping[str, str]],
) -> tuple[int, str, Optional[float]]:
    """``(status, body, Retry-After in seconds)``."""
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=TIMEOUT_S)
        ) as session:
            async with session.request(
                method, url, params=params, json=body, headers=headers
            ) as resp:
                return (
                    resp.status,
                    await resp.text(),
                    retry_after_s(resp.headers.get("Retry-After")),
                )
    except TimeoutError:
        raise RouterError(router, f"no answer within {TIMEOUT_S:g}s") from None
    except aiohttp.ClientError as e:
        raise RouterError(
            router, f"could not be reached ({type(e).__name__})"
        ) from None


def instruction(router: str, raw: Any) -> Instruction:
    """One router instruction ``{programId, accounts: [{pubkey, isSigner,
    isWritable}], data: <base64>}`` as a solders Instruction."""
    try:
        metas = [
            AccountMeta(
                Pubkey.from_string(a["pubkey"]),
                bool(a["isSigner"]),
                bool(a["isWritable"]),
            )
            for a in raw["accounts"]
        ]
        return Instruction(
            Pubkey.from_string(raw["programId"]),
            base64.b64decode(raw["data"], validate=True),
            metas,
        )
    except (KeyError, TypeError, ValueError) as e:
        raise RouterError(
            router,
            f"answered an instruction that does not read ({e}): {str(raw)[:200]}",
        ) from None


def _check_core(
    router: str, ix: Instruction, intent: ExecuteRouterSwap, wrapped: list[int]
) -> None:
    """Refuse a core instruction a swap for ``intent``'s owner does not need
    (the module docstring); ``wrapped`` sums the lamports wrapped so far."""
    program = str(ix.program_id)
    data = bytes(ix.data)
    keys = [str(a.pubkey) for a in ix.accounts]
    owner = intent.owner
    wsol = native.ata_address(owner, accounts.NATIVE_MINT, accounts.TOKEN_PROGRAM)

    def refuse(what: str) -> RouterError:
        return RouterError(
            router, f"answered {what}, which a swap for {owner} does not need"
        )

    if program == COMPUTE_BUDGET:
        if not data or data[0] not in _BUDGET_KEPT:
            raise refuse(f"a compute-budget instruction {data[:1].hex() or 'empty'}")
        return
    if program == ASSOCIATED_TOKEN_PROGRAM:
        if data not in _ATA_CREATES or len(keys) < 6:
            raise refuse(f"an associated-token instruction {data[:1].hex()}")
        payer, ata, wallet, mint, _, token_program = keys[:6]
        if (
            payer not in (owner, intent.fee_payer)
            or wallet != owner
            or token_program not in accounts.TOKEN_PROGRAMS
            or ata != native.ata_address(owner, mint, token_program)
        ):
            raise refuse(f"an associated token account {ata} for {wallet}")
        return
    if program == accounts.SYSTEM_PROGRAM:
        if len(data) != 12 or data[0:4] != _SYSTEM_TRANSFER.to_bytes(4, "little"):
            raise refuse(f"a System instruction {data[:4].hex()}")
        lamports = int.from_bytes(data[4:12], "little")
        if keys[:2] != [owner, wsol] or intent.tokenIn != accounts.NATIVE_MINT:
            raise refuse(f"a transfer of {lamports} lamports to {keys[1:2]}")
        wrapped.append(lamports)
        return
    if program in accounts.TOKEN_PROGRAMS:
        if data == bytes([_TOKEN_SYNC_NATIVE]) and keys[:1] == [wsol]:
            return
        if data == bytes([_TOKEN_CLOSE]) and keys[:3] == [wsol, owner, owner]:
            return
        raise refuse(f"a token instruction {data[:1].hex()} on {keys[:3]}")
    raise RouterError(
        router, f"answered an instruction of an undeclared program {program}"
    )


def operation(
    router: str,
    raws: list[Any],
    discriminators: Mapping[str, Mapping[bytes, str]],
    intent: ExecuteRouterSwap,
    in_amount: Optional[int],
) -> list[Instruction]:
    """A router's instructions for ``intent``, in order, without the
    compute-unit limit and price the pipeline sets, and without a repeat of a
    compute-budget instruction of one type. Refused when one is from a
    program the adapter does not declare and is not a core instruction a swap
    needs (:func:`_check_core`), when it wraps more SOL than ``in_amount``
    (the swap's input; the most it may spend, for an exact-out swap), or is a
    declared program's instruction the adapter does not declare."""
    out = []
    budget_seen: set[int] = set()
    wrapped: list[int] = []
    for raw in raws:
        ix = instruction(router, raw)
        program = str(ix.program_id)
        data = bytes(ix.data)
        if program == COMPUTE_BUDGET and data:
            # The runtime refuses a second instruction of one compute-budget type
            # (a router can answer its heap frame twice): keep the first.
            if data[0] in _BUDGET_SET_BY_PIPELINE or data[0] in budget_seen:
                continue
            budget_seen.add(data[0])
        if program in discriminators:
            if not any(data.startswith(d) for d in discriminators[program]):
                raise RouterError(
                    router,
                    f"answered an instruction of {program} it does not declare (data {data[:8].hex()})",
                )
        else:
            _check_core(router, ix, intent, wrapped)
        out.append(ix)
    if not out:
        raise RouterError(router, "answered no instructions")
    if wrapped and (in_amount is None or sum(wrapped) > in_amount):
        raise RouterError(
            router,
            f"wraps {sum(wrapped)} lamports for a swap of {in_amount} in",
        )
    return out


def lookup_tables(router: str, addresses: Any) -> list[str]:
    """The lookup tables a router's instructions compile against."""
    if not isinstance(addresses, list):
        raise RouterError(
            router, f"answered lookup tables that are not a list: {addresses!r}"
        )
    for address in addresses:
        try:
            Pubkey.from_string(address)
        except (ValueError, TypeError):
            raise RouterError(
                router, f"answered a lookup table that is not an address: {address!r}"
            ) from None
    return list(addresses)


def requested_in(router: str, value: Any, what: str, requested: int) -> int:
    """An exact-in swap's input: the amount the user asked to swap
    (``requested``, raw), once the router's own ``value`` for it is read and
    is no more than that. What SOL is wrapped for is the request, never a
    figure the router answered."""
    answered = amount(router, value, what)
    if answered > requested:
        raise RouterError(
            router, f"answered a {what} of {answered}, more than the {requested} asked"
        )
    return requested


def amount(router: str, value: Any, what: str) -> int:
    """A raw amount a router answered, as an int."""
    try:
        parsed = int(str(value))
    except (TypeError, ValueError):
        raise RouterError(
            router, f"answered a {what} that is not an amount: {value!r}"
        ) from None
    if parsed < 0:
        raise RouterError(router, f"answered a negative {what}: {value!r}")
    return parsed


def impact_pct(router: str, value: Any) -> Optional[float]:
    """A route router's ``priceImpactPct`` in percent. Jupiter and DFlow
    answer it as a fraction ("0.008" is 0.8%: 50 SOL into META, against its
    0.1 SOL quote's price, 2026-10-13), never as a percent. None when the
    router gave none."""
    if value is None:
        return None
    try:
        return float(Decimal(str(value)) * 100)
    except InvalidOperation:
        raise RouterError(
            router, f"answered a priceImpactPct that is not a number: {value!r}"
        ) from None


def carried_build(
    router: str,
    quote: Quote,
    discriminators: Mapping[str, Mapping[bytes, str]],
    intent: ExecuteRouterSwap,
) -> Built:
    """The build a quote carries, for a router that builds as it quotes: its
    instructions (checked again) and lookup tables."""
    if quote.adapter != router:
        raise RouterError(router, f"cannot build a quote from {quote.adapter}")
    return Built(
        steps=[
            Step(
                instructions=operation(
                    router,
                    list(quote.details["instructions"]),
                    discriminators,
                    intent,
                    quote.details.get("max_in", quote.in_amount),
                ),
                lookup_tables=list(quote.details["lookup_tables"]),
            )
        ]
    )


class Router:
    """What every router adapter shares: it quotes a swap within a route
    budget — the router's own parameters that bound how many accounts a route
    may use, loosest first — and can quote it again within the next tighter
    one when the transaction came out too large."""

    name: ClassVar[str]
    #: Parameters that bound a route's size, loosest first.
    budgets: ClassVar[tuple[Mapping[str, Any], ...]] = ({},)

    async def quote_within(
        self, intent: ExecuteRouterSwap, ctx: Context, budget: Mapping[str, Any]
    ) -> Quote:
        raise NotImplementedError

    def endpoint(self) -> str:
        """Where this router is called and on which tier, for the startup log:
        whether its key is set, never the key."""
        raise NotImplementedError

    def swap(self, intent: Intent) -> ExecuteRouterSwap:
        if not isinstance(intent, ExecuteRouterSwap):
            raise RouterError(self.name, f"builds swaps, not a {type(intent).__name__}")
        return intent

    async def quote(self, intent: Intent, ctx: Context) -> Quote:
        return await self._quote(self.swap(intent), ctx, 0)

    async def requote(
        self, intent: Intent, ctx: Context, quote: Quote
    ) -> Optional[Quote]:
        """``intent`` quoted within the next tighter budget than ``quote``'s,
        or ``None`` when there is none."""
        tighter = quote.details["budget"] + 1
        if tighter >= len(self.budgets):
            return None
        return await self._quote(self.swap(intent), ctx, tighter)

    async def _quote(
        self, intent: ExecuteRouterSwap, ctx: Context, index: int
    ) -> Quote:
        quote = await self.quote_within(intent, ctx, self.budgets[index])
        return dataclasses.replace(quote, details={**quote.details, "budget": index})
