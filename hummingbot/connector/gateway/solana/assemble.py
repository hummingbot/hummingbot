"""Instructions into a v0 transaction: compute budget, priority fee, fee payer,
lookup tables, and a size the network accepts.

The compute-unit limit comes from simulation (plus a margin), the price from
``getRecentPrioritizationFees`` on the accounts the transaction writes, clamped
to :data:`PRIORITY_MIN`..:data:`PRIORITY_MAX`. Lookup tables are read once per
process (:func:`hummingbot.connector.gateway.solana.accounts.lookup_table`). A transaction over
:data:`TX_MAX_BYTES` is refused with what it is made of, largest first, so the
caller knows what to shorten.
"""

from __future__ import annotations

import asyncio
import base64
import math

import condor_tx_py as native
from solders.address_lookup_table_account import AddressLookupTableAccount
from solders.hash import Hash
from solders.instruction import Instruction
from solders.keypair import Keypair
from solders.message import Message, MessageV0, to_bytes_versioned
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.transaction import VersionedTransaction

from hummingbot.connector.gateway.solana import accounts
from hummingbot.connector.gateway.solana.ix import to_solders
from hummingbot.connector.gateway.solana.rpc import Rpc

#: The most bytes a transaction may take on the wire.
TX_MAX_BYTES = 1232
#: The most compute units a transaction may ask for.
CU_MAX = 1_400_000
#: Simulated units × this, plus what the two compute-budget instructions cost
#: themselves, is the limit a transaction asks for.
CU_MARGIN = 1.1
CU_OVERHEAD = 450
#: The priority fee, in micro-lamports per compute unit: the 75th percentile of
#: recent fees on the accounts written, never below the floor or above the cap.
PRIORITY_PERCENTILE = 75
PRIORITY_MIN = 100_000
PRIORITY_MAX = 1_000_000
#: What each signature costs, in lamports.
LAMPORTS_PER_SIGNATURE = 5_000


class TooLarge(ValueError):
    """A transaction over :data:`TX_MAX_BYTES`, with what it is made of."""

    def __init__(self, message: str, size: int):
        super().__init__(message)
        self.size = size
        self.limit = TX_MAX_BYTES


async def tables(rpc: Rpc, addresses: list[str]) -> list[AddressLookupTableAccount]:
    """The lookup tables at ``addresses``, as the compiler takes them."""
    read = await asyncio.gather(*(accounts.lookup_table(rpc, a) for a in addresses))
    return [
        AddressLookupTableAccount(
            Pubkey.from_string(address), [Pubkey.from_string(k) for k in keys]
        )
        for address, keys in zip(addresses, read)
    ]


async def latest_blockhash(rpc: Rpc) -> tuple[str, int]:
    """``(blockhash, last_valid_block_height)``."""
    result = await rpc.call("getLatestBlockhash", [{"commitment": "confirmed"}])
    value = result["value"]
    return value["blockhash"], int(value["lastValidBlockHeight"])


def compute_limit(simulated_units: int) -> int:
    """The limit for a transaction that simulated at ``simulated_units``."""
    return min(CU_MAX, math.ceil(simulated_units * CU_MARGIN) + CU_OVERHEAD)


async def priority_fee(rpc: Rpc, writable: list[str]) -> int:
    """Micro-lamports per compute unit for a transaction writing ``writable``."""
    recent = await rpc.call("getRecentPrioritizationFees", [writable[:128]])
    fees = sorted(int(r["prioritizationFee"]) for r in recent)
    if not fees:
        return PRIORITY_MIN
    at = fees[min(len(fees) - 1, (len(fees) * PRIORITY_PERCENTILE) // 100)]
    return max(PRIORITY_MIN, min(PRIORITY_MAX, at))


def compile_message(
    payer: str,
    instructions: list[Instruction],
    blockhash: str,
    lookup_tables: list[AddressLookupTableAccount],
    *,
    units: int,
    price: int,
) -> MessageV0:
    """The v0 message: the compute budget first, then ``instructions``."""
    budget = [
        to_solders(native.compute_unit_limit(units)),
        to_solders(native.compute_unit_price(price)),
    ]
    return MessageV0.try_compile(
        Pubkey.from_string(payer),
        budget + instructions,
        lookup_tables,
        Hash.from_string(blockhash),
    )


def signers(message: MessageV0) -> list[str]:
    """Every key that must sign ``message``, the fee payer first."""
    return [
        str(k) for k in message.account_keys[: message.header.num_required_signatures]
    ]


def transaction(message: MessageV0, ephemeral: list[Keypair]) -> VersionedTransaction:
    """``message`` with ``ephemeral`` keypairs' signatures in place and every
    other slot empty, for the wallet (and anyone else) to fill."""
    required = signers(message)
    by_key = {str(k.pubkey()): k for k in ephemeral}
    stray = sorted(set(by_key) - set(required))
    if stray:
        raise ValueError(
            f"the build's signers {', '.join(stray)} sign nothing in this transaction"
        )
    payload = to_bytes_versioned(message)
    sigs = [
        by_key[k].sign_message(payload) if k in by_key else Signature.default()
        for k in required
    ]
    return VersionedTransaction.populate(message, sigs)


def encode(tx: VersionedTransaction) -> str:
    return base64.b64encode(bytes(tx)).decode()


def keys(
    message: Message | MessageV0, lookup_tables: list[AddressLookupTableAccount]
) -> list[str]:
    """Every account the message names, in index order: its static keys, then
    each lookup table's writable addresses, then their read-only ones."""
    by_table = {str(t.key): [str(a) for a in t.addresses] for t in lookup_tables}
    writable: list[str] = []
    readonly: list[str] = []
    for lookup in getattr(message, "address_table_lookups", []):
        table = by_table[str(lookup.account_key)]
        writable += [table[i] for i in lookup.writable_indexes]
        readonly += [table[i] for i in lookup.readonly_indexes]
    return [str(k) for k in message.account_keys] + writable + readonly


def writable_keys(
    message: MessageV0, lookup_tables: list[AddressLookupTableAccount]
) -> list[str]:
    everything = keys(message, lookup_tables)
    return [k for i, k in enumerate(everything) if message.is_maybe_writable(i)]


def network_fee(message: MessageV0, units: int, price: int) -> int:
    """What the fee payer pays the network, in lamports: its signatures and
    its priority fee."""
    return LAMPORTS_PER_SIGNATURE * message.header.num_required_signatures + math.ceil(
        units * price / 1_000_000
    )


def signed_size(message: MessageV0) -> int:
    """The bytes ``message`` takes as a transaction, once signed."""
    count = message.header.num_required_signatures
    return len(
        bytes(VersionedTransaction.populate(message, [Signature.default()] * count))
    )


def check_size(message: MessageV0, names: list[str]) -> None:
    """Refuse a message over :data:`TX_MAX_BYTES` once signed, naming its
    instructions (``names``, one per instruction after the compute budget)
    largest first and the accounts no lookup table holds."""
    size = signed_size(message)
    if size <= TX_MAX_BYTES:
        return
    static = [str(k) for k in message.account_keys]
    parts = []
    for name, ix in zip(names, list(message.instructions)[2:]):
        ix_bytes = 1 + 1 + len(bytes(ix.accounts)) + 2 + len(bytes(ix.data))
        parts.append(
            (ix_bytes, f"{name}: {ix_bytes} bytes, {len(bytes(ix.accounts))} accounts")
        )
    parts.sort(reverse=True)
    raise TooLarge(
        f"The transaction is {size:,} bytes, {size - TX_MAX_BYTES:,} over the {TX_MAX_BYTES:,}-byte limit. "
        f"Its instructions, largest first: {'; '.join(p for _, p in parts)}. "
        f"{len(static)} accounts are named in full (32 bytes each), not through a lookup table. "
        "Shorten it: put those accounts in a lookup table, split the operation, or drop an optional step.",
        size,
    )
