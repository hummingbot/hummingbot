"""Venue adapters: what quotes and builds an intent, and the registry of them.

An adapter **declares** what it may put in a transaction: its ``name``, its
``program_ids`` (id -> program name) and, per program, its instruction
``discriminators`` (leading data bytes -> instruction name). It implements
``quote(intent, ctx)`` and ``build(intent, quote, ctx)``. The declarations are
what the decoder names instructions by, so an adapter that declares nothing
cannot be registered.

``build`` answers a :class:`Built`: one or more steps (:class:`Step`), each one
transaction: its instructions, the lookup tables they compile against and any
ephemeral signers. The pipeline (:mod:`.prepare`) assembles, sizes and simulates
each step.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar, Mapping, Optional, Protocol, runtime_checkable

from solders.instruction import Instruction
from solders.keypair import Keypair
from solders.pubkey import Pubkey

from hummingbot.connector.gateway.solana.intents import Intent
from hummingbot.connector.gateway.solana.rpc import Rpc


@dataclass(frozen=True)
class Quote:
    """What an adapter would build. ``details`` is the adapter's own (a
    router's quote response), handed back to its ``build`` unchanged; the
    amounts, in raw units, are what callers compare quotes by."""

    adapter: str
    details: Mapping[str, Any]
    in_amount: Optional[int] = None
    out_amount: Optional[int] = None
    min_out: Optional[int] = None
    #: An LP open or add's: what it takes from the owner, raw per mint (the
    #: pipeline checks the owner holds it before anything is built).
    deposits: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Step:
    """One transaction of a build."""

    instructions: list[Instruction]
    lookup_tables: list[str] = field(default_factory=list)
    #: Keypairs the build generated and that must sign (a new position account).
    signers: list[Keypair] = field(default_factory=list)
    #: What this transaction is called ("create", "second step").
    label: str = ""
    #: The compute units a step that depends on an earlier one needs: its
    #: simulation fails until that one lands, so it cannot be measured.
    compute_units: Optional[int] = None
    #: A step built at a fixed fee: its compute price, in micro-lamports a
    #: unit, with its limit in ``compute_units``. It is compiled at them and
    #: simulated once as it is sent, not measured by a trial: a step that
    #: moves all its payer's SOL, whose amount was worked out from that fee
    #: (a batch move's, INV-732).
    compute_price: Optional[int] = None
    #: It does its work only once the step before it lands (a DLMM close
    #: after the claims that empty the position): its simulation passes now
    #: but measures none of that work. It is built and simulated again then,
    #: as a step whose simulation fails is (``PreparedStep.after_previous``);
    #: its ``compute_units``, if any, is the least limit it is built with.
    after_previous: bool = False
    #: What the signer should know that the instructions do not say (a
    #: Token-2022 transfer fee withheld from what the recipient gets).
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Built:
    """An adapter's build of one intent: its transactions, in the order they land."""

    steps: list[Step]
    #: Accounts the build creates that its caller will want: {"table": ...},
    #: {"mint": ...}, {"position": ...}.
    created: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.steps or any(not step.instructions for step in self.steps):
            raise ValueError(
                "a build is at least one step, and every step has instructions"
            )


@dataclass(frozen=True)
class Context:
    """What an adapter may use: the RPC."""

    rpc: Rpc


@runtime_checkable
class Adapter(Protocol):
    name: ClassVar[str]
    program_ids: ClassVar[Mapping[str, str]]
    discriminators: ClassVar[Mapping[str, Mapping[bytes, str]]]

    async def quote(self, intent: Intent, ctx: Context) -> Quote:
        ...

    async def build(self, intent: Intent, quote: Quote, ctx: Context) -> Built:
        ...


class RegistryError(ValueError):
    """An adapter that cannot be registered, or one that is not."""


class Registry:
    """Every adapter the module can build with, and what their programs'
    instructions are called."""

    def __init__(self) -> None:
        self._adapters: dict[str, Adapter] = {}
        #: program id → (program name, [(discriminator, instruction name)] longest first)
        self._programs: dict[str, tuple[str, list[tuple[bytes, str]]]] = {}

    def register(self, adapter: Adapter) -> Adapter:
        """Add ``adapter``. Refused unless it declares a name, at least one
        program and, for every program, at least one discriminator; and when a
        program another adapter declares is named differently or an instruction
        of it is."""
        name = getattr(adapter, "name", None)
        programs = getattr(adapter, "program_ids", None)
        discriminators = getattr(adapter, "discriminators", None)
        if not name:
            raise RegistryError(f"{type(adapter).__name__} declares no name")
        if name in self._adapters:
            raise RegistryError(f"an adapter named {name!r} is already registered")
        if not programs:
            raise RegistryError(f"adapter {name!r} declares no program_ids")
        if not isinstance(discriminators, Mapping):
            raise RegistryError(f"adapter {name!r} declares no discriminators")
        undeclared = [p for p in programs if not discriminators.get(p)]
        if undeclared:
            raise RegistryError(
                f"adapter {name!r} declares no instruction discriminators for {', '.join(undeclared)}"
            )
        stray = [p for p in discriminators if p not in programs]
        if stray:
            raise RegistryError(
                f"adapter {name!r} declares discriminators for undeclared programs {', '.join(stray)}"
            )
        for program, program_name in programs.items():
            try:
                Pubkey.from_string(program)
            except ValueError:
                raise RegistryError(
                    f"adapter {name!r} declares a program id that is not an address: {program!r}"
                ) from None
            for disc in discriminators[program]:
                if not isinstance(disc, bytes) or not disc:
                    raise RegistryError(
                        f"adapter {name!r}: a discriminator of {program_name} is empty or not bytes"
                    )
            known = self._programs.get(program)
            if known is not None:
                self._check_agrees(
                    name, program, program_name, discriminators[program], known
                )

        if not isinstance(adapter, Adapter):
            raise RegistryError(f"adapter {name!r} does not implement quote and build")
        self._adapters[name] = adapter
        for program, program_name in programs.items():
            entries = dict(self._programs.get(program, (program_name, []))[1])
            entries.update(discriminators[program])
            ordered = sorted(entries.items(), key=lambda kv: -len(kv[0]))
            self._programs[program] = (program_name, ordered)
        return adapter

    @staticmethod
    def _check_agrees(
        adapter: str,
        program: str,
        program_name: str,
        discriminators: Mapping[bytes, str],
        known: tuple[str, list[tuple[bytes, str]]],
    ) -> None:
        known_name, known_entries = known
        if known_name != program_name:
            raise RegistryError(
                f"adapter {adapter!r} names {program} {program_name!r}; it is {known_name!r}"
            )
        for disc, ix_name in discriminators.items():
            for known_disc, known_ix in known_entries:
                if known_disc == disc and known_ix != ix_name:
                    raise RegistryError(
                        f"adapter {adapter!r} names {program_name} instruction {disc.hex()} "
                        f"{ix_name!r}; it is {known_ix!r}"
                    )

    def adapter(self, name: str) -> Adapter:
        try:
            return self._adapters[name]
        except KeyError:
            raise RegistryError(
                f"no adapter named {name!r}; there are {sorted(self._adapters)}"
            ) from None

    def adapters(self) -> list[Adapter]:
        return list(self._adapters.values())

    def programs(self) -> dict[str, str]:
        """Every program an adapter declares: id → name."""
        return {program: known[0] for program, known in self._programs.items()}

    def instructions(self, program: str) -> list[str]:
        """The names of ``program``'s declared instructions; none for a
        program no adapter declares."""
        known = self._programs.get(program)
        return [name for _, name in known[1]] if known else []

    def program_name(self, program: str) -> Optional[str]:
        known = self._programs.get(program)
        return known[0] if known else None

    def instruction_name(self, program: str, data: bytes) -> Optional[str]:
        """The declared name of the instruction ``data`` starts with, the
        longest matching discriminator winning; ``None`` if none matches."""
        known = self._programs.get(program)
        if known is None:
            return None
        for disc, name in known[1]:
            if data.startswith(disc):
                return name
        return None


#: The module's registry: every adapter registers here on import.
REGISTRY = Registry()
