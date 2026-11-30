"""``submit(signed) -> signature``: a signed transaction sent to the network.

Before anything is sent the transaction is checked the way a wallet's
mistakes show up: every required signature is present and verifies over the
exact message bytes (a message mutated after signing would be dropped by the
network and never land), and its blockhash is still one the cluster accepts
(a transaction signed after it expired is refused with that reason, and
nothing is sent). It then goes out with preflight, so a transaction that fails
is refused with its program error and logs rather than sent to fail on chain.

A build's ephemeral signatures (a new position account's) are merged back
first: some wallets re-serialize a transaction with only their own.
Resending until it lands is :func:`hummingbot.connector.gateway.solana.monitor.monitor`'s job.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from solders.message import to_bytes_versioned
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.transaction import VersionedTransaction

from hummingbot.connector.gateway.solana.rpc import Rpc, RpcError

_MUTATED = (
    "The message differs from what was signed: it was changed after it was built "
    "(or after the wallet signed). Sign the built transaction as it is and send it back unchanged."
)


class SubmitError(RuntimeError):
    """A transaction refused before or at sending, so it was not sent: the
    node answered a JSON-RPC error. ``logs`` when preflight ran it."""

    def __init__(self, message: str, logs: Optional[list[str]] = None):
        super().__init__(message)
        self.logs = logs or []


class SendUnanswered(RuntimeError):
    """The node did not answer the send (a timeout, a broken connection, an
    answer that is not JSON-RPC): it may have forwarded the transaction all
    the same. Never "not sent": the caller keeps its in-flight record and
    follows the signature (:func:`hummingbot.connector.gateway.solana.monitor.monitor`), which says
    whether it landed or expired."""


@dataclass(frozen=True)
class ExtraSignature:
    """An ephemeral signer's signature from the build, base64."""

    pubkey: str
    signature: str


#: Gateway's transaction status codes (``SubmitResponse.status``,
#: ``PollResponse.txStatus``).
TX_CONFIRMED, TX_PENDING, TX_FAILED, TX_NOT_FOUND = 1, 0, -1, -2


def signed(
    signedTransaction: str, extraSigners: Sequence[ExtraSignature] = ()
) -> VersionedTransaction:
    """Gateway's ``SubmitRequest`` (``POST /chains/solana/submit``):
    ``signedTransaction`` (base64) with the build's ``extraSigners`` merged
    back in, every required signature present and verifying. Raises
    :class:`SubmitError`."""
    try:
        tx = VersionedTransaction.from_bytes(base64.b64decode(signedTransaction))
    except ValueError as e:
        raise SubmitError(f"The signed transaction does not decode: {e}") from None
    message = tx.message
    required = [
        str(k) for k in message.account_keys[: message.header.num_required_signatures]
    ]
    signatures = list(tx.signatures)
    for index, signer in enumerate(extraSigners):
        if signer.pubkey not in required:
            raise SubmitError(
                f"extra signer {index} ({signer.pubkey}) is not a required signer of this "
                "transaction: pass the extra signers of the same build"
            )
        try:
            signatures[required.index(signer.pubkey)] = Signature.from_bytes(
                base64.b64decode(signer.signature)
            )
        except ValueError as e:
            raise SubmitError(
                f"extra signer {index} ({signer.pubkey}) is malformed: {e}"
            ) from None
    payload = to_bytes_versioned(message)
    for index, key in enumerate(required):
        signature = signatures[index]
        if signature == Signature.default():
            who = " (the fee payer)" if index == 0 else ""
            raise SubmitError(
                f"The transaction is missing the signature for {key}{who}. Sign it before submitting."
            )
        if not signature.verify(Pubkey.from_string(key), payload):
            raise SubmitError(f"The signature for {key} does not verify. {_MUTATED}")
    return VersionedTransaction.populate(message, signatures)


def wire(tx: VersionedTransaction) -> str:
    return base64.b64encode(bytes(tx)).decode()


async def submit(rpc: Rpc, tx: VersionedTransaction) -> dict[str, Any]:
    """Send ``tx`` (from :func:`signed`) with preflight: Gateway's
    ``SubmitResponse``, ``{signature, status, fee}``, with ``status`` 0
    (sent, not yet confirmed) and no ``fee``: the module follows the
    transaction with :func:`hummingbot.connector.gateway.solana.monitor.monitor` (or
    :func:`hummingbot.connector.gateway.solana.monitor.poll`), not within the send.
    Raises :class:`SubmitError` when its blockhash has expired or the node
    answers the send with a JSON-RPC error (preflight's with the program
    error and its logs): nothing was sent. Raises :class:`SendUnanswered`
    when the node does not answer the send: it may have gone out."""
    blockhash = str(tx.message.recent_blockhash)
    valid = await rpc.call("isBlockhashValid", [blockhash, {"commitment": "processed"}])
    if not valid["value"]:
        raise SubmitError(
            "The transaction expired before it was sent: Solana accepts one for about a minute "
            "after it is built. Nothing was sent; build and sign it again."
        )
    options = {
        "encoding": "base64",
        "skipPreflight": False,
        "preflightCommitment": "confirmed",
        "maxRetries": 0,
    }
    try:
        signature = await rpc.call("sendTransaction", [wire(tx), options])
    except RpcError as e:
        if e.error is None:
            # No JSON-RPC error answer: the node may have forwarded it.
            raise SendUnanswered(
                f"The Solana RPC did not answer the send of {tx.signatures[0]} ({e}); "
                "it may have been sent, so it is followed on chain"
            ) from None
        data = e.error.get("data") or {}
        if isinstance(data, dict) and data.get("err") is not None:
            logs = list(data.get("logs") or [])
            raise SubmitError(
                f"The transaction fails in preflight: {data['err']}", logs[-12:]
            ) from None
        raise SubmitError(f"The RPC did not take the transaction: {e}") from None
    if signature != str(tx.signatures[0]):
        raise SubmitError(
            f"The RPC answered signature {signature}, not the transaction's {tx.signatures[0]}"
        )
    return {"signature": signature, "status": TX_PENDING, "fee": None}


async def rebroadcast(rpc: Rpc, transaction: str) -> None:
    """Send ``transaction`` (base64) again, without preflight: a copy that was
    dropped gets another chance, one that landed is ignored by the cluster."""
    options = {"encoding": "base64", "skipPreflight": True, "maxRetries": 0}
    try:
        await rpc.call("sendTransaction", [transaction, options])
    except RpcError:
        # "already processed", or a node that is briefly unreachable: the
        # monitor reads the signature's status either way.
        pass
