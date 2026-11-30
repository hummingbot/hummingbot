"""Accounts read from the chain, every one at one slot: what adapters hand to
Rust as bytes, and what a simulation is compared against.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
from typing import Optional

import condor_tx_py as native
from solders.address_lookup_table_account import AddressLookupTable

from hummingbot.connector.gateway.solana.rpc import Rpc, fresh_reads

SYSTEM_PROGRAM = "11111111111111111111111111111111"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
TOKEN_PROGRAMS = (TOKEN_PROGRAM, TOKEN_2022_PROGRAM)
LOOKUP_TABLE_PROGRAM = "AddressLookupTab1e1111111111111111111111111"
NATIVE_MINT = "So11111111111111111111111111111111111111112"
#: Circle's USDC: what a MetaDAO raise takes, and its fee is paid in.
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
CLOCK_SYSVAR = "SysvarC1ock11111111111111111111111111111111"
SOL_DECIMALS = 9

#: The most accounts one ``getMultipleAccounts`` reads.
READ_MAX = 100
#: How often a read whose runs landed on different slots is tried again.
SLOT_ATTEMPTS = 5


class AccountsError(RuntimeError):
    """Accounts that could not be read as asked."""


@dataclass(frozen=True)
class Account:
    lamports: int
    owner: str
    data: bytes
    executable: bool = False

    @property
    def is_wallet(self) -> bool:
        """A System-owned account with no data: somebody's wallet."""
        return self.owner == SYSTEM_PROGRAM and not self.data


@dataclass(frozen=True)
class TokenAccount:
    mint: str
    owner: str
    amount: int
    delegate: Optional[str]
    close_authority: Optional[str]
    #: Frozen by its mint's freeze authority: nothing moves in or out.
    frozen: bool
    #: What Token-2022's transfer fee withheld in it, outside ``amount``.
    withheld: int


@dataclass(frozen=True)
class Mint:
    address: str
    program: str
    decimals: int
    supply: int
    #: Token-2022's transfer fee in force: ``(bps, maximum raw units)``.
    transfer_fee: Optional[tuple[int, int]]
    #: Token-2022's transfer-hook program, if the mint has one.
    transfer_hook: Optional[str]
    #: Token-2022's pausable extension, paused now: its transfers fail.
    paused: bool
    #: Token-2022's non-transferable extension: it can't be sent at all.
    non_transferable: bool
    #: Token-2022's default account state is frozen: a new account for it
    #: starts frozen until its freeze authority thaws it.
    default_frozen: bool
    #: Token-2022's permanent delegate, who may move it out of any account.
    permanent_delegate: Optional[str]
    #: Who may freeze any account of it (and so the balance in it), if anyone.
    freeze_authority: Optional[str]

    def withheld(self, amount: int) -> int:
        """What a transfer of ``amount`` raw units withholds at the recipient
        (Token-2022's transfer fee in force); 0 for a mint without one."""
        if self.transfer_fee is None:
            return 0
        bps, maximum = self.transfer_fee
        return native.transfer_fee_on(bps, maximum, amount)


def parse(raw: Optional[dict]) -> Optional[Account]:
    """An RPC account (``encoding: base64``), or ``None`` for one that does not exist."""
    if raw is None:
        return None
    return Account(
        lamports=int(raw["lamports"]),
        owner=raw["owner"],
        data=base64.b64decode(raw["data"][0]),
        executable=bool(raw.get("executable")),
    )


def token_account(account: Optional[Account]) -> Optional[TokenAccount]:
    """``account`` as an SPL Token or Token-2022 account, or ``None`` if it is not one."""
    if account is None or account.owner not in TOKEN_PROGRAMS:
        return None
    try:
        read = native.read_token_account(account.owner, account.data)
    except native.NativeError:
        return None
    return TokenAccount(*read)


def mint(address: str, account: Optional[Account], epoch: int) -> Mint:
    """``account`` read as the mint ``address``, at ``epoch`` (for Token-2022's
    transfer fee). Raises AccountsError when it is not a mint."""
    if account is None:
        raise AccountsError(f"mint {address} does not exist")
    if account.owner not in TOKEN_PROGRAMS:
        raise AccountsError(
            f"{address} is owned by {account.owner}, not a token program"
        )
    try:
        program, decimals, supply, fee_bps, fee_max, hook, *flags = native.read_mint(
            account.owner, account.data, epoch
        )
    except native.NativeError as e:
        raise AccountsError(f"{address} is not a mint: {e}") from None
    return Mint(
        address,
        program,
        decimals,
        supply,
        (fee_bps, fee_max) if fee_bps is not None else None,
        hook,
        *flags,
    )


def decimals(address: str, account: Account) -> int:
    """The decimals of the mint ``address`` from its account (which the
    epoch, used only for a Token-2022 transfer fee, does not change)."""
    return mint(address, account, epoch=0).decimals


async def read(
    rpc: Rpc,
    keys: list[str],
    min_slot: Optional[int] = None,
    *,
    shared: Optional[float] = None,
) -> tuple[int, dict[str, Optional[Account]]]:
    """``(slot, {key: account})``: every key read at one slot, :data:`READ_MAX`
    at a time, no earlier than ``min_slot`` when it is given; runs that land
    on different slots are read again. ``shared``: public accounts, each run's
    read shared with every process for that many seconds (``Rpc.call``); a
    shared run that names a missing account is not reused (it may be made
    since), and runs that land on different slots are read again from the
    chain."""
    unique = list(dict.fromkeys(keys))
    if not unique:
        raise AccountsError("no accounts to read")
    chunks = [unique[i:i + READ_MAX] for i in range(0, len(unique), READ_MAX)]
    options: dict = {"encoding": "base64", "commitment": "confirmed"}
    if min_slot is not None:
        options["minContextSlot"] = min_slot

    async def runs(share: Optional[float]) -> list:
        return await asyncio.gather(
            *(
                rpc.call(
                    "getMultipleAccounts",
                    [chunk, options],
                    shared=share,
                    valid=_all_found,
                )
                if share is not None
                else rpc.call("getMultipleAccounts", [chunk, options])
                for chunk in chunks
            )
        )

    for attempt in range(SLOT_ATTEMPTS):
        if attempt == 0:
            results = await runs(shared)
        else:
            with fresh_reads():
                results = await runs(None)
        slots = {r["context"]["slot"] for r in results}
        if len(slots) == 1:
            found: dict[str, Optional[Account]] = {}
            for chunk, result in zip(chunks, results):
                found |= {
                    key: parse(value) for key, value in zip(chunk, result["value"])
                }
            return slots.pop(), found
    raise AccountsError(
        f"{len(unique)} accounts could not be read at one slot in {SLOT_ATTEMPTS} tries"
    )


def _all_found(result: dict) -> bool:
    """A shared ``getMultipleAccounts`` that found every account it names."""
    return None not in result["value"]


@dataclass(frozen=True)
class Clock:
    """The chain's clock as a program reads it: the Clock sysvar."""

    slot: int
    unix_timestamp: int


async def clock(rpc: Rpc) -> Clock:
    """The Clock sysvar, confirmed: the slot (offset 0) and its unix time
    (offset 32). Always readable, unlike ``getBlockTime`` of the newest slot,
    which an RPC may not have yet."""
    value = (
        await rpc.call(
            "getAccountInfo",
            [CLOCK_SYSVAR, {"encoding": "base64", "commitment": "confirmed"}],
        )
    )["value"]
    if value is None:
        raise AccountsError("the chain has no Clock sysvar")
    data = base64.b64decode(value["data"][0])
    return Clock(
        slot=int.from_bytes(data[0:8], "little"),
        unix_timestamp=int.from_bytes(data[32:40], "little", signed=True),
    )


async def epoch(rpc: Rpc) -> int:
    return int((await rpc.call("getEpochInfo", [{"commitment": "confirmed"}]))["epoch"])


#: How long a read of what never changes once an account is made (a mint's
#: decimals, a pool's program and mints) is shared by every process (INV-629).
STATIC_TTL_S = 24 * 3600


async def decimals_of(rpc: Rpc, addresses: list[str]) -> dict[str, int]:
    """Each mint's decimals, read once a :data:`STATIC_TTL_S` for every
    process (a mint's decimals never change). Raises AccountsError for one
    that is not a mint."""
    if not addresses:
        return {}
    _, found = await read(rpc, addresses, shared=STATIC_TTL_S)
    return {address: decimals(address, found[address]) for address in found}


async def mints(rpc: Rpc, addresses: list[str]) -> dict[str, Mint]:
    """Each mint in ``addresses``, read. Raises AccountsError for one that is not a mint."""
    if not addresses:
        return {}
    (_, accounts), current = await asyncio.gather(read(rpc, addresses), epoch(rpc))
    return {
        address: mint(address, accounts[address], current)
        for address in dict.fromkeys(addresses)
    }


@dataclass(frozen=True)
class End:
    """One side of a token transfer: its owner, whose associated account it
    moves through, and how that account is named to whoever reads why the
    transfer can't happen ("your account", "the keeper's account")."""

    owner: str
    name: str


def why_blocked(
    mint: Mint, ends: list[tuple[str, Optional[TokenAccount]]]
) -> Optional[str]:
    """Why a transfer of ``mint`` between ``ends`` — each ``(name, account)``,
    the account ``None`` while it does not exist yet — fails right now, in
    words that follow the token's name ("is paused right now; its transfers
    fail"); ``None`` when nothing in the mint or the accounts stops it."""
    if mint.paused:
        return "is paused right now; its transfers fail"
    if mint.non_transferable:
        return "is non-transferable; it can't be sent at all"
    for name, account in ends:
        if account is None and mint.default_frozen:
            return (
                f"starts every new account frozen, and {name} for it is not open "
                "yet; a transfer into it fails until its freeze authority thaws it"
            )
        if account is not None and account.frozen:
            return (
                f"is frozen in {name}; its transfers fail until its freeze "
                "authority thaws it"
            )
    return None


async def blocked(
    rpc: Rpc, transfers: dict[str, list[End]], known: Optional[dict[str, Mint]] = None
) -> dict[str, str]:
    """For each mint of ``transfers`` (mint → the ends its transfer goes
    through) whose transfer fails right now, why (:func:`why_blocked`).
    ``known``: mints already read."""
    tokens = [m for m in transfers if m != NATIVE_MINT]
    if not tokens:
        return {}
    read_now = [m for m in tokens if known is None or m not in known]
    found = {**(known or {}), **(await mints(rpc, read_now) if read_now else {})}
    places = {
        (m, end.owner): native.ata_address(end.owner, m, found[m].program)
        for m in tokens
        for end in transfers[m]
    }
    _, held = await read(rpc, list(places.values())) if places else (0, {})
    out = {}
    for m in tokens:
        why = why_blocked(
            found[m],
            [
                (end.name, token_account(held[places[(m, end.owner)]]))
                for end in transfers[m]
            ],
        )
        if why is not None:
            out[m] = why
    return out


#: Lookup tables already read, by address. A table only grows (and ours is
#: frozen), so an address it held stays where it was: a cached copy can miss a
#: newer entry, never misplace one.
_TABLES: dict[str, list[str]] = {}


async def lookup_table(rpc: Rpc, address: str, *, fresh: bool = False) -> list[str]:
    """The addresses lookup table ``address`` holds, read once per process
    (``fresh``: read again, for a build that changes it)."""
    if address in _TABLES and not fresh:
        return _TABLES[address]
    result = await rpc.call(
        "getAccountInfo", [address, {"encoding": "base64", "commitment": "confirmed"}]
    )
    account = parse(result["value"])
    if account is None:
        raise AccountsError(f"lookup table {address} does not exist")
    if account.owner != LOOKUP_TABLE_PROGRAM:
        raise AccountsError(
            f"{address} is not an address lookup table (owner {account.owner})"
        )
    try:
        table = AddressLookupTable.deserialize(account.data)
    except ValueError as e:
        raise AccountsError(f"lookup table {address} does not read: {e}") from None
    addresses = [str(key) for key in table.addresses]
    _TABLES[address] = addresses
    return addresses
