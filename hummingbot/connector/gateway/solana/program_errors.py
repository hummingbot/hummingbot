"""The program errors a failed simulation is read as, from its logs.

A program that fails logs ``Program <id> failed: custom program error: 0x…``,
and so does each program that called it, with the same code: the first such
line names the program the error comes from. Only codes read from a program's
own IDL are named here (Jupiter v6's and DFlow's swap orchestrator's, fetched
from their on-chain IDL accounts); any other failure stays as the chain said it.

:func:`plain` reads the failures a user meets most in one sentence: a
wallet short of SOL (the System program's ``insufficient lamports``), short of
a token (the Token program's ``insufficient funds``), or a price that moved
past the swap's slippage; or a transaction that would leave the wallet below
the SOL it must keep (``InsufficientFundsForRent`` on its fee payer). Any other
failure whose program logs an Anchor error (``AnchorError ... Error Code: X.
Error Number: N. Error Message: M.``) is read as that program says it: an
oracle-priced pool's ``PriceExpired`` inside a route, for example (INV-163).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional, Sequence

JUPITER = "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4"
DFLOW = "DF1ow4tspfHX9JwWJsAb9epbkA8hmpSEAtxXy1V27QBH"
ORCA_WHIRLPOOL = "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc"
RAYDIUM_CLMM = "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK"

_FAILED = re.compile(r"^Program (\w+) failed: custom program error: 0x([0-9a-fA-F]+)$")
_LAMPORTS = re.compile(r"Transfer: insufficient lamports (\d+), need (\d+)")
#: What the Token programs log when an account holds less than it sends.
_TOKEN_FUNDS = "Error: insufficient funds"
#: What an Anchor program logs when it fails with one of its own errors.
_ANCHOR = re.compile(
    r"AnchorError\b.*?Error Code: (\w+)\. Error Number: (\d+)\. Error Message: (.+?)\.?$"
)
LAMPORTS_PER_SOL = 1_000_000_000


@dataclass(frozen=True)
class ProgramError:
    """A program's custom error: its program, code and IDL name, and whether
    it means the price moved past the swap's slippage."""

    program: str
    code: int
    name: str
    slippage: bool = False


#: (program, code) → the error, as each program's IDL names it.
KNOWN: dict[tuple[str, int], ProgramError] = {
    (e.program, e.code): e
    for e in (
        ProgramError(JUPITER, 6001, "Jupiter SlippageToleranceExceeded", True),
        ProgramError(JUPITER, 6024, "Jupiter InsufficientFunds"),
        ProgramError(DFLOW, 15001, "DFlow SlippageLimitExceeded", True),
        # A deposit that would take more than its maximum, a withdrawal that would give less than its minimum.
        ProgramError(ORCA_WHIRLPOOL, 6017, "Orca TokenMaxExceeded", True),
        ProgramError(ORCA_WHIRLPOOL, 6018, "Orca TokenMinSubceeded", True),
        # A deposit or withdrawal past its limits, then a swap past its minimum out or maximum in.
        ProgramError(RAYDIUM_CLMM, 6017, "Raydium PriceSlippageCheck", True),
        ProgramError(RAYDIUM_CLMM, 6018, "Raydium TooLittleOutputReceived", True),
        ProgramError(RAYDIUM_CLMM, 6019, "Raydium TooMuchInputPaid", True),
    )
}


def read(logs: Sequence[str]) -> Optional[ProgramError]:
    """The known error a failed simulation's ``logs`` end in: the first
    program that failed with a custom error, when its code is in
    :data:`KNOWN`; ``None`` otherwise."""
    for line in logs:
        found = _FAILED.match(line.strip())
        if found:
            return KNOWN.get((found.group(1), int(found.group(2), 16)))
    return None


def anchor(logs: Sequence[str]) -> Optional[str]:
    """The first Anchor error the ``logs`` hold, as its program says it
    (``PriceExpired (6001): The price was expired``); ``None`` when they hold
    none."""
    for line in logs:
        found = _ANCHOR.search(line.strip())
        if found:
            name, number, message = found.groups()
            return f"{name} ({number}): {message}"
    return None


def lamports_short(logs: Sequence[str]) -> Optional[tuple[int, int]]:
    """``(held, needed)`` in lamports when a simulation failed because the
    payer held less SOL than a System transfer (a payment, or the rent of an
    account it opens) takes; ``None`` otherwise."""
    for line in logs:
        found = _LAMPORTS.search(line)
        if found:
            return int(found[1]), int(found[2])
    return None


def sol(lamports: int) -> str:
    """Lamports in SOL, at most 4 places, trailing zeros cut."""
    value = (Decimal(lamports) / LAMPORTS_PER_SOL).quantize(Decimal("0.0001"))
    return format(value.normalize(), "f")


def leaves_payer_short(error: str) -> bool:
    """Whether a failed transaction's ``error`` is that it would leave its
    fee payer (account 0, the wallet) holding less than the rent it must
    keep."""
    return "InsufficientFundsForRent" in error and "'account_index': 0" in error


def short_of_sol(error: str, logs: Sequence[str]) -> bool:
    """Whether a simulation failed because the wallet holds too little SOL:
    for a transfer it makes, or for the rent it must keep after."""
    return lamports_short(logs) is not None or leaves_payer_short(error)


#: The transaction errors of a fee payer that cannot pay the network fee:
#: one the chain has no record of (a new wallet with no SOL), and one with
#: too little SOL. Each fails the transaction before any program runs.
PAYER_NO_ACCOUNT = "AccountNotFound"
PAYER_SHORT_OF_FEE = "InsufficientFundsForFee"


def payer_cannot_pay_fee(error: str) -> bool:
    """Whether a failed transaction's ``error`` is that its fee payer (the
    wallet) cannot pay the network fee."""
    return _bare(error) in (PAYER_NO_ACCOUNT, PAYER_SHORT_OF_FEE)


def _bare(error: str) -> str:
    """A transaction error the chain gave as a bare name (``AccountNotFound``),
    without the quotes its text may carry."""
    return error.strip().strip("'\"")


def wallet_short(error: str, logs: Sequence[str]) -> bool:
    """Whether a simulation failed only because the wallet holds too little:
    SOL for a transfer it makes, for the rent it must keep or for the network
    fee; or a token it sends (the Token programs' ``insufficient funds``,
    Jupiter's ``InsufficientFunds``). INV-812: such a swap is still quoted,
    marked not signable."""
    if short_of_sol(error, logs) or payer_cannot_pay_fee(error):
        return True
    if any(_TOKEN_FUNDS in line for line in logs):
        return True
    known = read(logs)
    return known is not None and known.name == "Jupiter InsufficientFunds"


def plain(error: str, logs: Sequence[str]) -> Optional[str]:
    """A failed simulation's cause in words a user reads, from its
    ``error`` and ``logs``; ``None`` when it is none this module knows."""
    if _bare(error) == PAYER_NO_ACCOUNT:
        return "the wallet holds no SOL to pay the network fee"
    if _bare(error) == PAYER_SHORT_OF_FEE:
        return "the wallet holds too little SOL to pay the network fee"
    short = lamports_short(logs)
    if short is not None:
        held, needed = short
        return f"it needs {sol(needed)} SOL, and the wallet holds {sol(held)} SOL"
    if leaves_payer_short(error):
        return "it would leave the wallet with less SOL than it must keep for rent"
    if any(_TOKEN_FUNDS in line for line in logs):
        return "the wallet holds less of a token than it sends"
    known = read(logs)
    if known is None:
        return anchor(logs)
    if known.slippage:
        return "the price moved past your slippage"
    return f"{known.name} ({known.code})"


def raw(error: str, logs: Sequence[str]) -> str:
    """A failed simulation's own error and, when the logs hold one, the line
    where a program failed, for a cause :func:`plain` cannot name: the text
    stays true to the chain's, never a guess."""
    failed = next(
        (
            line.strip()
            for line in reversed(logs)
            if line.strip().startswith("Program ") and " failed" in line
        ),
        None,
    )
    return f"{error}" + (f" ({failed})" if failed else "")
