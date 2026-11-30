"""A transaction as its signer is shown it: every instruction named, what the
simulation says leaves and arrives, and a warning for a payment to a wallet
that is neither the signer's nor the keeper's.

Instructions are named by the Rust core for the programs it knows (System,
Compute Budget, SPL Token, Token-2022, Associated Token Account, Memo, Address
Lookup Table) and by the adapters' declarations for the venues (the registry
the caller hands in); anything else shows as its program's address, "unknown".
"""

from __future__ import annotations

import base64
from typing import Optional

import condor_tx_py as native
from solders.address_lookup_table_account import AddressLookupTableAccount
from solders.instruction import AccountMeta, Instruction
from solders.message import Message, MessageV0
from solders.pubkey import Pubkey
from solders.transaction import VersionedTransaction

from hummingbot.connector.gateway.solana import assemble, simulate
from hummingbot.connector.gateway.solana.adapter import Registry
from hummingbot.connector.gateway.solana.assemble import keys as message_keys
from hummingbot.connector.gateway.solana.ix import from_solders
from hummingbot.connector.gateway.solana.prepared import BalanceChange, DecodedInstruction, Simulation
from hummingbot.connector.gateway.solana.rpc import Rpc

UNKNOWN = "unknown"

#: The programs the Rust core decodes, by id.
CORE_PROGRAMS = {
    "11111111111111111111111111111111": "System",
    "ComputeBudget111111111111111111111111111111": "Compute Budget",
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA": "SPL Token",
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb": "Token-2022",
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL": "Associated Token Account",
    "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr": "Memo",
    "AddressLookupTab1e1111111111111111111111111": "Address Lookup Table",
}


def program_name(program: str, registry: Registry) -> str:
    """A program's name: the core's, an adapter's declaration, or its address."""
    return CORE_PROGRAMS.get(program) or registry.program_name(program) or program


def _writable(message: Message | MessageV0, index: int) -> bool:
    if isinstance(message, MessageV0):
        return message.is_maybe_writable(index)
    header = message.header
    signed = header.num_required_signatures
    if index < signed:
        return index < signed - header.num_readonly_signed_accounts
    return index < len(message.account_keys) - header.num_readonly_unsigned_accounts


def instructions(
    message: Message | MessageV0, lookup_tables: list[AddressLookupTableAccount]
) -> list[Instruction]:
    """``message``'s instructions with every account resolved."""
    keys = message_keys(message, lookup_tables)
    static = len(message.account_keys)
    out = []
    for compiled in message.instructions:
        metas = [
            AccountMeta(
                Pubkey.from_string(keys[i]),
                i < static and message.is_signer(i),
                _writable(message, i),
            )
            for i in bytes(compiled.accounts)
        ]
        out.append(
            Instruction(
                Pubkey.from_string(keys[compiled.program_id_index]),
                bytes(compiled.data),
                metas,
            )
        )
    return out


def describe(ix: Instruction, registry: Registry) -> DecodedInstruction:
    """One instruction named: by the core, else by its adapter's declaration."""
    decoded = native.decode_instruction(from_solders(ix))
    if decoded is not None:
        program, name, fields = decoded
        return DecodedInstruction(program=program, name=name, fields=dict(fields))
    program = str(ix.program_id)
    return DecodedInstruction(
        program=program_name(program, registry),
        name=registry.instruction_name(program, bytes(ix.data)) or UNKNOWN,
    )


def describe_all(
    message: Message | MessageV0,
    lookup_tables: list[AddressLookupTableAccount],
    registry: Registry,
) -> list[DecodedInstruction]:
    return [describe(ix, registry) for ix in instructions(message, lookup_tables)]


def payees(simulation: Simulation, signer: str) -> list[BalanceChange]:
    """What wallets other than the signer receive. A wallet is an ed25519 key
    (on the curve); a program's vault authority is an address derived off it,
    so a pool's side of a swap is not one."""
    return [
        c
        for c in simulation.changes
        if c.delta > 0
        and c.owner != signer
        and Pubkey.from_string(c.owner).is_on_curve()
    ]


def transaction_message(transaction: str) -> Message | MessageV0:
    """The message of a base64 transaction, legacy or v0 (the module builds
    v0; a transaction from elsewhere may be either)."""
    return VersionedTransaction.from_bytes(base64.b64decode(transaction)).message


def memo_text(decoded: list[DecodedInstruction]) -> Optional[str]:
    """The text of the transaction's one memo; None without one."""
    texts = [d.fields["text"] for d in decoded if d.program == "Memo"]
    if len(texts) > 1:
        raise ValueError(f"{len(texts)} memos in one transaction")
    return texts[0] if texts else None


async def preview(rpc: Rpc, transaction: str) -> Simulation:
    """Any built transaction (base64, legacy or v0) simulated, with the
    balance changes of every owner it touches: the accounts it names, the
    signer's among them (a transaction writes no account it does not name)."""
    message = transaction_message(transaction)
    lookups = [
        str(lookup.account_key)
        for lookup in getattr(message, "address_table_lookups", [])
    ]
    tables = await assemble.tables(rpc, lookups)
    return await simulate.simulate(rpc, transaction, message_keys(message, tables))
