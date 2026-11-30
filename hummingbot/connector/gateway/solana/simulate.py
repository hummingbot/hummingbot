"""A transaction simulated on mainnet, and what it would change.

``simulateTransaction`` runs with ``sigVerify: false`` (nobody has signed yet)
and ``replaceRecentBlockhash: true``, returning in one call every account it
names as it would be after it, so all of them at one slot (never runs that
could each land on a slot of its own). Those are compared with the same
accounts read just before
(:func:`hummingbot.connector.gateway.solana.accounts.read`, the simulation no earlier than that slot):
SOL for every wallet, and every token account by its owner and mint. That is
the sign card's "what leaves and what arrives", taken from the chain rather
than from what the build says about itself.

The read and the simulation are two calls, and another transaction can land
between them: a fee paid to the keeper by another wallet, at the same time.
The difference would then count it as this transaction's. So the accounts are
read once more after the simulation (no earlier than its slot), and each
wallet's holdings (:func:`wallet_holdings`, what the card shows) must be the
same in both reads: then the simulation started from them. When another
transaction moved one, the whole is done again, at most :data:`ATTEMPTS`
times (:func:`run`).
"""

from __future__ import annotations

import base64
import struct
from dataclasses import dataclass
from typing import Optional

from solders.pubkey import Pubkey
from solders.transaction import VersionedTransaction

from hummingbot.connector.gateway.solana import accounts
from hummingbot.connector.gateway.solana.accounts import SOL_DECIMALS, Account
from hummingbot.connector.gateway.solana.prepared import BalanceChange, Made, Minted, Simulation
from hummingbot.connector.gateway.solana.rpc import Rpc, reads_fresh

#: How many of a failed simulation's last log lines are kept.
LOG_LINES = 12
#: The Rent sysvar: what an account must hold to be rent-exempt, as the chain
#: charges it now. Read with the accounts a simulation compares, at their slot.
RENT_SYSVAR = "SysvarRent111111111111111111111111111111111"
#: What every account is charged for besides its data.
ACCOUNT_HEADER_BYTES = 128
#: How often a simulation is run again when another transaction moved a
#: wallet's holdings while it ran (:func:`run`).
ATTEMPTS = 5


@dataclass(frozen=True)
class Rent:
    """The Rent sysvar's terms."""

    lamports_per_byte_year: int
    exemption_threshold: float

    @classmethod
    def of(cls, account: Optional[Account]) -> "Rent":
        if account is None or len(account.data) < 16:
            raise SimulationError("the Rent sysvar could not be read")
        per_byte_year, threshold = struct.unpack_from("<Qd", account.data)
        return cls(per_byte_year, threshold)

    def exempt(self, data_len: int) -> int:
        """The lamports an account of ``data_len`` bytes needs to be
        rent-exempt (the runtime's ``Rent::minimum_balance``)."""
        return int(
            (ACCOUNT_HEADER_BYTES + data_len)
            * self.lamports_per_byte_year
            * self.exemption_threshold
        )


class SimulationError(RuntimeError):
    """The simulation could not be run (not: it ran and the transaction failed)."""


async def run(
    rpc: Rpc, transaction: str, keys: list[str]
) -> tuple[dict, dict[str, Optional[Account]], dict[str, Optional[Account]]]:
    """``(value, before, after)``: the simulation's value (its ``err``,
    ``logs`` and ``unitsConsumed``) and ``keys`` before and after it.
    ``keys`` are accounts the transaction names (the RPC returns no more than
    it names), so one simulation returns them all: ``after`` is one slot's,
    no earlier than the one ``before`` was read at. ``before`` also holds the
    Rent sysvar (:data:`RENT_SYSVAR`).

    ``before`` is the state the simulation started from for every wallet's
    holdings: ``keys`` are read again after it, no earlier than its slot, and
    a wallet's holdings that another transaction moved in between (a fee paid
    to the keeper by another wallet) make it run again. Raises
    :class:`SimulationError` when they still move after :data:`ATTEMPTS`
    runs."""
    moved: list[str] = []
    for _ in range(ATTEMPTS):
        slot, before = await accounts.read(rpc, [*keys, RENT_SYSVAR])
        result = await rpc.call(
            "simulateTransaction",
            [
                transaction,
                {
                    "encoding": "base64",
                    "sigVerify": False,
                    "replaceRecentBlockhash": True,
                    "commitment": "confirmed",
                    "minContextSlot": slot,
                    "innerInstructions": True,
                    "accounts": {"encoding": "base64", "addresses": keys},
                },
            ],
        )
        value = result["value"]
        if value.get("err") is not None:
            return value, before, {}
        _, again = await accounts.read(rpc, keys, min_slot=result["context"]["slot"])
        was, now = wallet_holdings(before), wallet_holdings(again)
        moved = sorted(
            {
                owner
                for owner, mint in set(was) | set(now)
                if was.get((owner, mint)) != now.get((owner, mint))
            }
        )
        if not moved:
            after = {
                key: accounts.parse(raw) for key, raw in zip(keys, value["accounts"])
            }
            return value, before, after
    raise SimulationError(
        f"another transaction moved the holdings of {', '.join(moved)} while this "
        f"one was simulated, {ATTEMPTS} times"
    )


def holdings(
    state: dict[str, Optional[Account]],
) -> dict[tuple[str, Optional[str]], int]:
    """``{(owner, mint): raw amount}``: each wallet's lamports (``mint`` None)
    and each token account's balance under its owner and mint."""
    held: dict[tuple[str, Optional[str]], int] = {}
    for key, account in state.items():
        if account is None:
            continue
        token = accounts.token_account(account)
        if token is not None:
            slot = (token.owner, token.mint)
            held[slot] = held.get(slot, 0) + token.amount
        elif account.is_wallet:
            held[(key, None)] = held.get((key, None), 0) + account.lamports
    return held


Holdings = dict[tuple[str, Optional[str]], int]


def wallet_holdings(state: dict[str, Optional[Account]]) -> Holdings:
    """:func:`holdings` of the owners that are wallets: an ed25519 key, on
    the curve. A program's vault authority is an address derived off it,
    so a pool's side of a trade, which other traders move every slot, is
    not one."""
    return {
        key: amount
        for key, amount in holdings(state).items()
        if Pubkey.from_string(key[0]).is_on_curve()
    }


def changes(
    pre: Holdings, post: Holdings, decimals: dict[str, int]
) -> list[BalanceChange]:
    """Every (owner, mint) whose balance moves between ``pre`` and ``post``
    (:func:`holdings`), with ``decimals`` per mint. A wallet or account the
    transaction empties or creates counts from or to 0."""
    out = []
    for owner, mint in sorted(set(pre) | set(post), key=lambda k: (k[0], k[1] or "")):
        was, now = pre.get((owner, mint), 0), post.get((owner, mint), 0)
        if was == now:
            continue
        places = SOL_DECIMALS if mint is None else decimals[mint]
        out.append(
            BalanceChange(
                owner=owner, mint=mint, before=was, after=now, decimals=places
            )
        )
    return out


#: Parsed inner instructions that move funds into an account: ``(program,
#: type) -> (destination field, amount path)``.
_TRANSFERS = {
    ("spl-token", "transfer"): ("destination", ("amount",)),
    ("spl-token", "transferChecked"): ("destination", ("tokenAmount", "amount")),
    ("spl-token-2022", "transfer"): ("destination", ("amount",)),
    ("spl-token-2022", "transferChecked"): (
        "destination",
        ("tokenAmount", "amount"),
    ),
    ("system", "transfer"): ("destination", ("lamports",)),
}


def credits(inner: Optional[list[dict]]) -> Optional[dict[str, int]]:
    """``{account: amount}``: what the simulation's inner instructions (as the
    RPC parses them) transfer into each account; None when it returned none."""
    if inner is None:
        return None
    paid: dict[str, int] = {}
    for group in inner:
        for ix in group["instructions"]:
            parsed = ix.get("parsed")
            if not isinstance(parsed, dict):
                continue
            kind = _TRANSFERS.get((ix.get("program"), parsed.get("type")))
            if kind is None:
                continue
            field, path = kind
            info = parsed["info"]
            amount = info
            for step in path:
                amount = amount[step]
            paid[info[field]] = paid.get(info[field], 0) + int(amount)
    return paid


def writable(transaction: str, keys: list[str]) -> set[str]:
    """The accounts ``transaction`` (base64) may write: its static keys the
    header marks writable, and — when ``keys`` lists the message's accounts
    in its order (the static keys, then each lookup's writable entries, then
    its read-only ones) — the writable entries its lookups resolve to."""
    message = VersionedTransaction.from_bytes(base64.b64decode(transaction)).message
    header = message.header
    static = [str(k) for k in message.account_keys]
    signed = header.num_required_signatures
    out = {
        key
        for i, key in enumerate(static)
        if i < signed - header.num_readonly_signed_accounts
        or signed <= i < len(static) - header.num_readonly_unsigned_accounts
    }
    if keys[: len(static)] == static:
        looked_up = sum(
            len(lookup.writable_indexes)
            for lookup in getattr(message, "address_table_lookups", [])
        )
        out |= set(keys[len(static):len(static) + looked_up])
    return out


def read_only(transaction: str, keys: list[str]) -> set[str]:
    """The accounts of ``keys`` that ``transaction`` (base64) can only read:
    its static keys the header does not mark writable and — when ``keys``
    lists the message's accounts in its order — its lookups' read-only
    entries. A lookup entry in a ``keys`` out of order is in neither set."""
    message = VersionedTransaction.from_bytes(base64.b64decode(transaction)).message
    static = [str(k) for k in message.account_keys]
    named = set(keys) if keys[: len(static)] == static else set(static) & set(keys)
    return named - writable(transaction, keys)


def _absent(account: Optional[Account]) -> bool:
    return account is None or account.lamports == 0


def _holds_rent(account: Optional[Account]) -> bool:
    """Whether ``account`` exists and its lamports are rent: not a wallet
    (System-owned, no data) and not a program."""
    return not _absent(account) and not account.is_wallet and not account.executable


def rent(
    before: dict[str, Optional[Account]],
    after: dict[str, Optional[Account]],
    writes: set[str],
    terms: Rent,
) -> tuple[int, int]:
    """``(paid, returned)``: the rent-exempt minimum of each account of
    ``writes`` that exists only ``after`` (made), and of each that exists only
    ``before`` (closed). The minimum, not the lamports held: what else an
    account holds (a curve's SOL, a wrapped-SOL account's amount) is a
    deposit, not rent. An account the transaction cannot write is neither
    made nor closed by it (a read the RPC answers with nothing is not a
    close)."""
    paid = returned = 0
    for key in writes:
        was, now = before.get(key), after.get(key)
        if _holds_rent(now) and _absent(was):
            paid += terms.exempt(len(now.data))
        elif _holds_rent(was) and _absent(now):
            returned += terms.exempt(len(was.data))
    return paid, returned


def made(
    before: dict[str, Optional[Account]],
    after: dict[str, Optional[Account]],
    writes: set[str],
    terms: Rent,
) -> dict[str, Made]:
    """Each account of ``writes`` that exists only ``after`` and holds rent
    (the accounts :func:`rent` counts as paid), by its address: its rent,
    its program and its token mint (INV-1039)."""
    out = {}
    for key in writes:
        was, now = before.get(key), after.get(key)
        if _holds_rent(now) and _absent(was):
            held = accounts.token_account(now)
            out[key] = Made(
                terms.exempt(len(now.data)),
                now.owner,
                None if held is None else held.mint,
            )
    return out


def made_token_accounts(
    before: dict[str, Optional[Account]],
    after: dict[str, Optional[Account]],
    writes: set[str],
) -> dict[str, str]:
    """``{address: token owner}`` of each token account among ``writes`` that
    exists only ``after``: what the transaction creates, by a top-level
    instruction or a program's CPI."""
    out = {}
    for key in writes:
        if accounts.token_account(before.get(key)) is not None:
            continue
        held = accounts.token_account(after.get(key))
        if held is not None:
            out[key] = held.owner
    return out


@reads_fresh
async def simulate(rpc: Rpc, transaction: str, keys: list[str]) -> Simulation:
    """``transaction`` (base64) simulated, with the balance changes of every
    owner among ``keys`` (all the accounts it names)."""
    value, before, after = await run(rpc, transaction, keys)
    units = int(value.get("unitsConsumed") or 0)
    if value.get("err") is not None:
        logs = list(value.get("logs") or [])[-LOG_LINES:]
        return Simulation(
            compute_units=units, changes=[], error=str(value["err"]), logs=logs
        )
    # A transaction changes no account it can only read. The RPC may answer
    # one with nothing (surfpool does, mainnet does not): that is no balance
    # gone to 0 (a position NFT's account, on a remove), so it is as before.
    unchanged = read_only(transaction, keys)
    after = {k: before.get(k) if k in unchanged else a for k, a in after.items()}
    pre, post = holdings(before), holdings(after)
    moved = sorted(
        {
            mint
            for key in set(pre) | set(post)
            if (mint := key[1]) and pre.get(key) != post.get(key)
        }
    )
    # A mint the transaction creates (a launch) exists only after it: its
    # decimals come from the simulation's own post-state, never a fetch. A
    # mint the transaction closes (a position NFT's, on close) is left behind
    # as a System account: its decimals are read from the chain as it is now.
    decimals = {
        m: accounts.decimals(m, account)
        for m in moved
        if (account := after.get(m)) is not None
        and account.owner in accounts.TOKEN_PROGRAMS
    }
    fetched = await accounts.mints(rpc, [m for m in moved if m not in decimals])
    decimals |= {m: mint.decimals for m, mint in fetched.items()}
    writes = writable(transaction, keys)
    terms = Rent.of(before.get(RENT_SYSVAR))
    paid, returned = rent(before, after, writes, terms)
    return Simulation(
        compute_units=units,
        changes=changes(pre, post, decimals),
        credits=credits(value.get("innerInstructions")),
        rent_paid=paid,
        rent_returned=returned,
        minted=minted(before, after),
        made_token_accounts=made_token_accounts(before, after, writes),
        made=made(before, after, writes, terms),
    )


def _mint(address: str, account: Optional[Account]) -> Optional[accounts.Mint]:
    """``account`` read as the mint ``address``; None when it is no mint."""
    if account is None or account.owner not in accounts.TOKEN_PROGRAMS:
        return None
    if accounts.token_account(account) is not None:
        return None
    try:
        return accounts.mint(address, account, epoch=0)
    except accounts.AccountsError:
        return None


def mint_authority(account: Account) -> Optional[str]:
    """A mint's mint authority, read from its first 36 bytes (a
    ``COption<Pubkey>``, the same in Token and Token-2022); None when it has
    none."""
    (tag,) = struct.unpack_from("<I", account.data)
    return str(Pubkey.from_bytes(account.data[4:36])) if tag else None


def minted(
    before: dict[str, Optional[Account]], after: dict[str, Optional[Account]]
) -> dict[str, Minted]:
    """``{mint: Minted}``: each mint among the accounts read whose supply is
    higher after the transaction than before it (a pool that pays its owner's
    fee in new LP tokens, as an SPL token-swap pool such as Saros does)."""
    out = {}
    for key, now in after.items():
        was_mint, now_mint = _mint(key, before.get(key)), _mint(key, now)
        if was_mint is None or now_mint is None or now is None:
            continue
        if now_mint.supply > was_mint.supply:
            out[key] = Minted(now_mint.supply - was_mint.supply, mint_authority(now))
    return out
