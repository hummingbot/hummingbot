"""What the Raydium adapters share: reading accounts at one slot, token-unit
amounts in raw units, and their programs' declared instructions (from the
Rust crate, which builds them)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

import condor_tx_py as native

from hummingbot.connector.gateway.solana import accounts
from hummingbot.connector.gateway.solana.intents import IntentError, raw_units
from hummingbot.connector.gateway.solana.rpc import Rpc

#: (owner program, data) — an account as the Rust crate takes it.
Account = tuple[str, bytes]

WSOL_MINT = "So11111111111111111111111111111111111111112"
ATA_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
#: Raydium's shared address lookup table (its programs, sysvars and common
#: mints), which every Raydium build compiles against.
RAYDIUM_LOOKUP_TABLE = "AcL1Vo8oy1ULiavEcjSUcwfBSForXMudcZvDZy5nzJkU"


def ata(owner: str, mint: str, program: str) -> str:
    """``owner``'s associated token account for ``mint`` under ``program``."""
    return native.ata_address(owner, mint, program)


@dataclass(frozen=True)
class Snapshot:
    """Accounts read at one slot, and the epoch they were read in."""

    slot: int
    epoch: int
    accounts: dict[str, Optional[Account]]

    def get(self, address: str, what: str) -> Account:
        account = self.accounts.get(address)
        if account is None:
            raise IntentError(f"{what} {address} does not exist")
        return account


async def read_accounts(rpc: Rpc, addresses: list[str]) -> Snapshot:
    """``addresses`` read at one slot, with the current epoch."""
    (slot, found), current = await asyncio.gather(
        accounts.read(rpc, addresses), accounts.epoch(rpc)
    )
    return Snapshot(
        slot=slot,
        epoch=current,
        accounts={
            key: None if acc is None else (acc.owner, acc.data)
            for key, acc in found.items()
        },
    )


def raw_amount(amount: Decimal, decimals: int, what: str) -> int:
    """``amount`` token units in raw units; refused when it has more decimal
    places than the mint (``0.0000000001`` of a 9-decimal token)."""
    scaled = amount.scaleb(decimals)
    if scaled != scaled.to_integral_value():
        raise IntentError(f"{what} {amount} has more than {decimals} decimal places")
    value = raw_units(amount, decimals, what)
    if value <= 0:
        raise IntentError(f"{what} {amount} is zero in raw units")
    return value


def units(raw: int, decimals: int) -> Decimal:
    return Decimal(raw).scaleb(-decimals)


def declared(program_name: str) -> tuple[dict[str, str], dict[str, dict[bytes, str]]]:
    """``(program_ids, discriminators)`` of one Raydium program, as the Rust
    crate declares them."""
    for program_id, name, instructions in native.raydium_programs():
        if name == program_name:
            return {program_id: name}, {
                program_id: {bytes(disc): ix for ix, disc in instructions}
            }
    raise LookupError(f"the Rust crate declares no program named {program_name!r}")
