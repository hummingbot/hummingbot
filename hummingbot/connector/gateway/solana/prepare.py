"""``prepare(intent) -> Prepared``: an intent built, assembled and simulated,
ready for its wallet to sign.

1. The intent's adapter quotes (unless the caller hands the quote it showed)
   and builds the operation: one or more transactions (steps), in order.
2. Each step is compiled as a v0 transaction with its lookup tables, sized,
   simulated whole under the highest compute limit, given a compute limit from
   that simulation and a priority fee, and compiled again; ephemeral signers
   sign it.
3. Each is decoded back from its bytes into a summary of what it does.

Nothing is added to an adapter's instructions but the compute budget.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
from typing import Optional

from solders.hash import Hash
from solders.instruction import CompiledInstruction
from solders.message import MessageV0
from solders.transaction import VersionedTransaction

from hummingbot.connector.gateway.solana import assemble, decode, program_errors, simulate
from hummingbot.connector.gateway.solana.adapter import REGISTRY, Adapter, Context, Quote, Step
from hummingbot.connector.gateway.solana.intents import Intent, Liquidity
from hummingbot.connector.gateway.solana.prepared import Prepared, PreparedStep, Summary
from hummingbot.connector.gateway.solana.rpc import Rpc, reads_fresh

COMPUTE_BUDGET = "ComputeBudget111111111111111111111111111111"
SET_COMPUTE_UNIT_LIMIT = 2


class PrepareError(RuntimeError):
    """A build the module will not hand to a wallet; ``details``, the raw
    facts behind its words when it has any (a failed simulation's logs)."""

    details: Optional[str] = None


class TooLarge(PrepareError):
    """A step over the transaction size limit: ``size`` and ``limit`` in bytes,
    so a caller can quote again (a shorter route) instead of reading the text."""

    def __init__(self, message: str, size: int, limit: int):
        super().__init__(message)
        self.size = size
        self.limit = limit


class SimulationFailed(PrepareError):
    """The transaction fails in simulation and so would fail on chain;
    ``known`` is the program error its logs end in, when it is one we can
    name (:mod:`.program_errors`). ``details`` is the chain's own error and logs."""

    def __init__(
        self,
        error: str,
        logs: list[str],
        known: Optional[program_errors.ProgramError] = None,
    ):
        cause = program_errors.plain(error, logs) or program_errors.raw(error, logs)
        super().__init__(
            "the transaction fails in simulation" + (f": {cause}" if cause else "")
        )
        self.error = error
        self.logs = logs
        self.known = known
        self.details = "\n".join([error, *logs])


class SlippageExceeded(SimulationFailed):
    """The transaction fails in simulation because the price moved past the
    swap's slippage since it was quoted: quoting again can cure it."""

    def __init__(self, error: str, logs: list[str], known: program_errors.ProgramError):
        super().__init__(error, logs, known)
        self.args = ("the price moved past your slippage; quote again",)


def simulation_failed(error: str, logs: list[str]) -> SimulationFailed:
    """A failed simulation as its refusal: :class:`SlippageExceeded` when its
    logs end in a router's slippage error, else :class:`SimulationFailed`."""
    known = program_errors.read(logs)
    if known is not None and known.slippage:
        return SlippageExceeded(error, logs, known)
    return SimulationFailed(error, logs, known)


def adapter_for(intent: Intent) -> Adapter:
    """The adapter that builds ``intent``: the one its ``adapter`` names."""
    name = getattr(intent, "adapter", None)
    if name is None:
        raise PrepareError(f"a {type(intent).__name__} names no adapter to build it")
    return REGISTRY.adapter(name)


def _check_range(intent: Intent, adapter: Adapter) -> None:
    """An LP open has a range exactly when its venue takes one, and a deposit
    names a strategy only on a venue that takes one."""
    if not isinstance(intent, Liquidity):
        return
    strategy = getattr(intent, "strategyType", None)
    if strategy is not None and not getattr(adapter, "takes_strategy", False):
        raise PrepareError(f"{adapter.name} takes no deposit strategy; give none")
    if intent.action != "open":
        return
    takes_range = getattr(adapter, "takes_range", None)
    if takes_range is None:
        raise PrepareError(f"{adapter.name} declares no takes_range: it does not open LP positions")
    if takes_range and not intent.has_range:
        raise PrepareError(f"{adapter.name} positions have a range: give lowerPrice and upperPrice")
    if not takes_range and intent.has_range:
        raise PrepareError(f"{adapter.name} positions are full range: give no lowerPrice or upperPrice")


async def _prepare_step(
    intent: Intent, adapter: Adapter, step: Step, index: int, blockhash: str, ctx: Context
) -> PreparedStep:
    """One step assembled, simulated and decoded."""
    label = step.label or intent.kind
    body = list(step.instructions)
    names = [f"{adapter.name} instruction {i + 1}" for i in range(len(body))]
    table_addresses = list(step.lookup_tables)
    tables = await assemble.tables(ctx.rpc, table_addresses)
    # The limit comes from a simulation of the whole transaction as it will be
    # sent, under the highest limit.
    trial = assemble.compile_message(
        intent.fee_payer, body, blockhash, tables, units=assemble.CU_MAX, price=0
    )
    try:
        assemble.check_size(trial, names)
    except assemble.TooLarge as e:
        raise TooLarge(
            f"{label}: {e} The build compiled against {len(table_addresses)} lookup table(s).",
            e.size,
            e.limit,
        ) from None
    # The priority fee reads only which accounts it writes, so it is asked for
    # while the simulation runs.
    simulation, price = await asyncio.gather(
        simulate.simulate(
            ctx.rpc,
            assemble.encode(assemble.transaction(trial, step.signers)),
            assemble.keys(trial, tables),
        ),
        assemble.priority_fee(ctx.rpc, assemble.writable_keys(trial, tables)),
    )
    if simulation.error is None:
        units = assemble.compute_limit(simulation.compute_units)
        if step.after_previous and step.compute_units is not None:
            # What it does once the one before it lands, which this simulation
            # did not measure.
            units = max(units, step.compute_units)
    elif index == 0:
        raise simulation_failed(simulation.error, simulation.logs)
    elif step.compute_units is None:
        raise PrepareError(
            f"step {index + 1} ({label}) fails in simulation ({simulation.error}) "
            f"and {adapter.name} declares no compute_units for it"
        )
    else:
        units = step.compute_units
    message = assemble.compile_message(
        intent.fee_payer, body, blockhash, tables, units=units, price=price
    )
    tx = assemble.transaction(message, step.signers)
    ephemeral = {str(s.pubkey()) for s in step.signers}
    return PreparedStep(
        label=label,
        transaction=assemble.encode(tx),
        signers=[k for k in assemble.signers(message) if k not in ephemeral],
        summary=Summary(
            instructions=decode.describe_all(message, tables, REGISTRY),
            network_fee=assemble.network_fee(message, units, price),
            notes=list(step.notes),
        ),
        simulation=simulation,
        lookup_tables=table_addresses,
        after_previous=simulation.error is not None or step.after_previous,
        ephemeral=list(step.signers),
    )


@reads_fresh
async def prepare(intent: Intent, ctx: Context, quote: Optional[Quote] = None) -> Prepared:
    """``intent`` built for its wallet to sign: every transaction it takes, in
    order, on one blockhash. ``quote``: the one the caller showed, built
    exactly; else the adapter quotes now."""
    adapter = adapter_for(intent)
    _check_range(intent, adapter)
    if quote is None:
        quote = await adapter.quote(intent, ctx)
    elif quote.adapter != adapter.name:
        raise PrepareError(f"a quote from {quote.adapter} cannot be built by {adapter.name}")
    (blockhash, last_valid), built = await asyncio.gather(
        assemble.latest_blockhash(ctx.rpc), adapter.build(intent, quote, ctx)
    )
    steps = await asyncio.gather(
        *(
            _prepare_step(intent, adapter, step, index, blockhash, ctx)
            for index, step in enumerate(built.steps)
        )
    )
    return Prepared(
        fee_payer=intent.fee_payer,
        steps=list(steps),
        recent_blockhash=blockhash,
        last_valid_block_height=last_valid,
        created=dict(built.created),
    )


async def refresh(rpc: Rpc, step: PreparedStep) -> tuple[PreparedStep, int]:
    """``step``, which failed in simulation until the one before it landed or
    does its work only then (:attr:`PreparedStep.after_previous`), built again
    now that it has: its instructions on a fresh blockhash, simulated under
    the highest limit and given the compute limit that simulation measured.
    Returns it with the last block height it is valid at. Refused as a failed
    simulation for one that still fails."""
    message = VersionedTransaction.from_bytes(base64.b64decode(step.transaction)).message
    if not isinstance(message, MessageV0):
        raise PrepareError("only a v0 transaction is built again")
    blockhash, last_valid = await assemble.latest_blockhash(rpc)
    tables = await assemble.tables(rpc, [str(t.account_key) for t in message.address_table_lookups])
    keys = assemble.keys(message, tables)
    fresh = _with(message, blockhash=blockhash, units=assemble.CU_MAX, keys=keys)
    simulation = await simulate.simulate(
        rpc, assemble.encode(assemble.transaction(fresh, step.ephemeral)), keys
    )
    if simulation.error is not None:
        raise simulation_failed(simulation.error, simulation.logs)
    sized = _with(fresh, units=assemble.compute_limit(simulation.compute_units), keys=keys)
    return (
        dataclasses.replace(
            step,
            transaction=assemble.encode(assemble.transaction(sized, step.ephemeral)),
            simulation=simulation,
            after_previous=False,
        ),
        last_valid,
    )


def _with(
    message: MessageV0,
    *,
    blockhash: Optional[str] = None,
    units: Optional[int] = None,
    keys: Optional[list[str]] = None,
) -> MessageV0:
    """``message`` on ``blockhash``, or with its ``SetComputeUnitLimit`` set
    to ``units`` (``keys``: its accounts, lookups resolved)."""
    instructions = list(message.instructions)
    if units is not None:
        if keys is None:
            raise PrepareError("a compute unit limit is set by the transaction's resolved accounts")
        found = False
        for i, ix in enumerate(instructions):
            data = bytes(ix.data)
            if keys[ix.program_id_index] == COMPUTE_BUDGET and data[:1] == bytes([SET_COMPUTE_UNIT_LIMIT]):
                instructions[i] = CompiledInstruction(
                    ix.program_id_index,
                    bytes([SET_COMPUTE_UNIT_LIMIT]) + units.to_bytes(4, "little"),
                    bytes(ix.accounts),
                )
                found = True
        if not found:
            raise PrepareError("the transaction sets no compute unit limit")
    return MessageV0(
        message.header,
        list(message.account_keys),
        Hash.from_string(blockhash) if blockhash else message.recent_blockhash,
        instructions,
        list(message.address_table_lookups),
    )
