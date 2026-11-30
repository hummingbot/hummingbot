"""The instruction exchange type between Rust and Python.

Rust hands an instruction to Python, and takes one back, as
``(program_id, [(pubkey, is_signer, is_writable)], data)`` with addresses in
base58 and data as bytes. Python works with ``solders`` Instructions; these
two functions are the only crossing.
"""

from __future__ import annotations

from solders.instruction import AccountMeta, Instruction
from solders.pubkey import Pubkey

#: An instruction as it crosses the Rust boundary.
Ix = tuple[str, list[tuple[str, bool, bool]], bytes]


def to_solders(ix: Ix) -> Instruction:
    """``ix`` as a solders Instruction; ValueError naming the bad part."""
    program_id, accounts, data = ix
    try:
        metas = [
            AccountMeta(Pubkey.from_string(key), signer, writable)
            for key, signer, writable in accounts
        ]
        return Instruction(Pubkey.from_string(program_id), bytes(data), metas)
    except ValueError as e:
        raise ValueError(
            f"an instruction for {program_id!r} names a bad address: {e}"
        ) from None


def from_solders(ix: Instruction) -> Ix:
    """A solders Instruction as it crosses to Rust."""
    return (
        str(ix.program_id),
        [(str(a.pubkey), a.is_signer, a.is_writable) for a in ix.accounts],
        bytes(ix.data),
    )
