"""What ``prepare(intent)`` hands back, ready for a wallet to sign."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from solders.keypair import Keypair


@dataclass(frozen=True)
class BalanceChange:
    """How one owner's balance of one asset moves, in raw units.
    ``mint`` is ``None`` for native SOL (lamports)."""

    owner: str
    mint: Optional[str]
    before: int
    after: int
    decimals: int

    @property
    def delta(self) -> int:
        return self.after - self.before


@dataclass(frozen=True)
class Minted:
    """New tokens of one mint that a transaction makes: its supply's rise, in
    raw units, and the mint's mint authority after it (None when it has
    none)."""

    amount: int
    authority: Optional[str]


@dataclass(frozen=True)
class Made:
    """An account a transaction creates (INV-1039): the rent it leaves in it
    (lamports, the rent-exempt minimum of its size), the program that owns
    it and, for a token account, its mint (None for any other account)."""

    rent: int
    program: str
    token_mint: Optional[str]


@dataclass(frozen=True)
class Simulation:
    """The transaction simulated against the current state (signatures
    unchecked, a fresh blockhash). ``error`` and ``logs`` are set when it
    fails: a build that depends on an earlier transaction can fail here and
    still be prepared (:attr:`hummingbot.connector.gateway.solana.adapter.Built.compute_units`)."""

    compute_units: int
    changes: list[BalanceChange]
    error: Optional[str] = None
    logs: list[str] = field(default_factory=list)
    #: What the transaction's inner instructions (a router's CPIs) transfer
    #: into each account, by its address: SPL token transfers in base units,
    #: System transfers in lamports. Read from the simulation itself, so no
    #: other transaction landing meanwhile counts. None when the RPC did not
    #: return inner instructions.
    credits: Optional[dict[str, int]] = None
    #: The rent the transaction leaves in the accounts it creates, and takes
    #: back from the accounts it closes, in lamports: the rent-exempt minimum
    #: of each one's size, counting only accounts it may write and never a
    #: wallet or a program (:func:`hummingbot.connector.gateway.solana.simulate.rent`). 0 when it failed.
    rent_paid: int = 0
    rent_returned: int = 0
    #: Each mint whose supply the transaction raises, by its address
    #: (:func:`hummingbot.connector.gateway.solana.simulate.minted`): a pool's LP tokens that pay its
    #: owner's fee are new tokens, not taken from any wallet.
    minted: dict[str, Minted] = field(default_factory=dict)
    #: Each token account the transaction creates, by its address: its token
    #: owner (:func:`hummingbot.connector.gateway.solana.simulate.made_token_accounts`), however it was
    #: created (a top-level create or a program's CPI).
    made_token_accounts: dict[str, str] = field(default_factory=dict)
    #: Each account the transaction creates and leaves rent in, by its
    #: address (:func:`hummingbot.connector.gateway.solana.simulate.made`, INV-1039): what of
    #: ``rent_paid`` is in it, so a caller can tell the rent a close returns.
    made: dict[str, Made] = field(default_factory=dict)


@dataclass(frozen=True)
class DecodedInstruction:
    """One instruction as the decoder names it."""

    program: str
    name: str
    fields: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Summary:
    """What one transaction of a build does, decoded from its bytes."""

    instructions: list[DecodedInstruction]
    #: What the fee payer pays the network (signatures and priority), in lamports.
    network_fee: int
    #: What else the signer should know (a Token-2022 transfer fee).
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class PreparedStep:
    """One transaction of a prepared build: unsigned v0 (base64; ephemeral
    signers already signed), its summary and its simulation. A step after
    the first whose simulation failed (it needs the one before it to land)
    carries that error and :attr:`after_previous`: a wallet that simulates
    what it signs fails it until then, so it is signed only once the one
    before it landed, built again on a fresh blockhash
    (:func:`hummingbot.connector.gateway.solana.prepare.refresh`)."""

    label: str
    transaction: str
    #: Every signature it still needs, in order; the fee payer first.
    signers: list[str]
    summary: Summary
    simulation: Simulation
    lookup_tables: list[str]
    #: It fails in simulation until the step before it lands.
    after_previous: bool = False
    #: The keypairs of the accounts it creates (a new position), which signed
    #: it: they sign it again when it is built again.
    ephemeral: list[Keypair] = field(default_factory=list, repr=False)


@dataclass(frozen=True)
class Prepared:
    """A build ready for its wallet: every transaction, in the order they
    must land, all on one blockhash, sent one after another, none after
    ``last_valid_block_height``; a step marked ``after_previous`` is built
    again on a fresh one before it is signed."""

    fee_payer: str
    steps: list[PreparedStep]
    recent_blockhash: str
    last_valid_block_height: int
    #: Accounts the build creates: {"table": ...}, {"mint": ...}.
    created: dict[str, str] = field(default_factory=dict)
