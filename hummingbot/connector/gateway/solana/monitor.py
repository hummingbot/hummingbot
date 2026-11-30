"""``monitor(signature, last_valid_block_height) -> status``: a sent
transaction followed until it is final.

Its status is read with ``getSignatureStatuses`` every
:data:`INTERVAL_S` — processed, confirmed, finalized — and, until it is
confirmed, the transaction is sent again each time (a dropped copy gets
another chance). It ends one of three ways:

- **finalized** (or the state asked for), with its slot;
- **failed** — it landed and a program refused it; the status names the
  instruction, its program and the program's error;
- **expired** — the chain's block height passed ``last_valid_block_height``
  and the signature never appeared: its blockhash is dead, it can never land,
  and nothing was spent. An expired transaction is never reported as failed.
"""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Awaitable, Callable, Literal, Optional

from solders.transaction import VersionedTransaction

from hummingbot.connector.gateway.solana.accounts import SOL_DECIMALS
from hummingbot.connector.gateway.solana.adapter import REGISTRY
from hummingbot.connector.gateway.solana.decode import program_name
from hummingbot.connector.gateway.solana.rpc import Rpc
from hummingbot.connector.gateway.solana.submit import TX_CONFIRMED, TX_FAILED, TX_NOT_FOUND, TX_PENDING, rebroadcast

INTERVAL_S = 2.0

State = Literal["pending", "processed", "confirmed", "finalized", "failed", "expired"]
#: The order a landing transaction's commitment moves through.
PROGRESS: tuple[State, ...] = ("pending", "processed", "confirmed", "finalized")


@dataclass(frozen=True)
class Status:
    signature: str
    state: State
    slot: Optional[int] = None
    #: A failed transaction's program error, in words.
    error: Optional[str] = None

    @property
    def landed(self) -> bool:
        return self.state in ("confirmed", "finalized")


def _program_names(transaction: Optional[str]) -> list[str]:
    """Each instruction's program, by name where an adapter declares it."""
    if transaction is None:
        return []
    message = VersionedTransaction.from_bytes(base64.b64decode(transaction)).message
    keys = [str(k) for k in message.account_keys]
    return [
        program_name(keys[ix.program_id_index], REGISTRY) for ix in message.instructions
    ]


def program_error(err: object, transaction: Optional[str] = None) -> str:
    """A transaction error in words: which instruction, of which program,
    failed with what (``Custom`` codes in decimal and hex)."""
    if isinstance(err, dict) and "InstructionError" in err:
        index, detail = err["InstructionError"]
        if isinstance(detail, dict) and "Custom" in detail:
            code = int(detail["Custom"])
            what = f"custom program error {code} (0x{code:x})"
        else:
            what = detail if isinstance(detail, str) else json.dumps(detail)
        programs = _program_names(transaction)
        program = f" ({programs[index]})" if 0 <= index < len(programs) else ""
        return f"instruction {index + 1}{program} failed: {what}"
    return err if isinstance(err, str) else json.dumps(err)


async def status(rpc: Rpc, signature: str) -> Optional[dict]:
    """The signature's status as the RPC reports it, or None when it has not
    seen it (searched through history, so a finalized one is found too)."""
    result = await rpc.call(
        "getSignatureStatuses", [[signature], {"searchTransactionHistory": True}]
    )
    return result["value"][0]


async def block_height(rpc: Rpc) -> int:
    return int(await rpc.call("getBlockHeight", [{"commitment": "confirmed"}]))


async def poll(rpc: Rpc, signature: str) -> dict[str, Any]:
    """Gateway's ``PollResponse`` for ``signature``: ``txStatus`` 1 once it
    landed (confirmed), -1 when it landed and failed (``error`` in the
    module's words, :func:`program_error`), 0 while the node has it but has
    not confirmed it, -2 when the node has not seen it (terminal once its
    blockhash is dead: :func:`resolve` says when). ``currentBlock`` is the
    slot, ``txBlock`` the transaction's, ``fee`` the network fee in SOL and
    ``txData`` the landed transaction as ``getTransaction`` answers it."""
    current = int(await rpc.call("getSlot", [{"commitment": "confirmed"}]))
    landed = await rpc.call(
        "getTransaction",
        [
            signature,
            {
                "encoding": "json",
                "maxSupportedTransactionVersion": 0,
                "commitment": "confirmed",
            },
        ],
    )
    answer: dict[str, Any] = {
        "currentBlock": current,
        "signature": signature,
        "txBlock": None,
        "fee": None,
        "error": None,
        "txData": None,
    }
    if landed is None:
        seen = await status(rpc, signature)
        return answer | {"txStatus": TX_NOT_FOUND if seen is None else TX_PENDING}
    meta = landed["meta"]
    err = meta.get("err")
    return answer | {
        "txBlock": landed["slot"],
        "txStatus": TX_CONFIRMED if err is None else TX_FAILED,
        "fee": Decimal(meta["fee"]).scaleb(-SOL_DECIMALS),
        "error": None if err is None else program_error(err),
        "txData": landed,
    }


async def resolve(
    rpc: Rpc,
    signature: str,
    last_valid_block_height: int,
    *,
    transaction: Optional[str] = None,
) -> Status:
    """``signature``'s state now, read once from the chain: landed
    (processed, confirmed or finalized), failed, expired (its blockhash is dead
    and it never appeared), or ``pending`` (not seen, and it still can land)."""
    seen = await status(rpc, signature)
    if seen is None and await block_height(rpc) > last_valid_block_height:
        # Its blockhash is dead: one last look, in case it landed at the edge.
        seen = await status(rpc, signature)
        if seen is None:
            return Status(signature, "expired")
    if seen is None:
        return Status(signature, "pending")
    if seen.get("err") is not None:
        return Status(
            signature,
            "failed",
            seen.get("slot"),
            program_error(seen["err"], transaction),
        )
    return Status(
        signature, seen.get("confirmationStatus") or "processed", seen.get("slot")
    )


async def monitor(
    rpc: Rpc,
    signature: str,
    last_valid_block_height: int,
    *,
    transaction: Optional[str] = None,
    until: State = "finalized",
    on_status: Optional[Callable[[Status], Awaitable[None]]] = None,
    interval_s: Optional[float] = None,
) -> Status:
    """Follow ``signature`` until it reaches ``until`` (processed, confirmed or
    finalized), fails, or expires. ``transaction`` (base64, signed) is sent
    again every ``interval_s`` until it is confirmed; ``on_status`` hears each
    change on the way."""
    if until not in PROGRESS[1:]:
        raise ValueError(
            f"monitor follows a transaction to processed, confirmed or finalized, not {until!r}"
        )
    last: State = "pending"
    while True:
        seen = await status(rpc, signature)
        if seen is not None and seen.get("err") is not None:
            return Status(
                signature,
                "failed",
                seen.get("slot"),
                program_error(seen["err"], transaction),
            )
        if seen is not None:
            state: State = seen.get("confirmationStatus") or "processed"
            if state != last:
                last = state
                if on_status is not None:
                    await on_status(Status(signature, state, seen.get("slot")))
            if PROGRESS.index(state) >= PROGRESS.index(until):
                return Status(signature, state, seen.get("slot"))
        elif await block_height(rpc) > last_valid_block_height:
            # Its blockhash is dead: one last look, in case it landed at the edge.
            seen = await status(rpc, signature)
            if seen is None:
                return Status(signature, "expired")
            continue
        if transaction is not None and last in ("pending", "processed"):
            await rebroadcast(rpc, transaction)
        await asyncio.sleep(INTERVAL_S if interval_s is None else interval_s)
